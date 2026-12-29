"""Small single-writer sync kernel with transactional edits and explicit send baselines."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import time

from .delta import Audience, Delivery, changes
from .schema import Rule, View


@dataclass(slots=True)
class _Cursor:
    revision: int | None = None
    visible: dict | None = None
    pending: Delivery | None = None
    inspected: int = -1


class Properties:
    def __init__(self, guid: int, schema: Rule, version: int, state: dict, *, revision=0,
                 entity_id=None):
        if type(guid) is not int or not 0 < guid < 1 << 64:
            raise ValueError('Expected target GUID')
        if type(version) is not int or version < 1 or type(revision) is not int or revision < 0:
            raise ValueError('Invalid version')
        schema.validate(state)
        if schema.kind is not dict or schema.nullable:
            raise ValueError('Expected a document schema')
        self.entity_id = entity_id
        self.guid = guid
        self.schema = schema
        self.version = version
        self.revision = revision
        self._queued = 0
        self.pending_mirror = False
        # revision includes reserved writes. It must not advance on async
        # acknowledgement: joint transactions compare it before/after their
        # own publication, including rollback (p10_scene, p8_mentor).
        # Ordinary live hits only advance delivery_revision.
        self.delivery_revision = revision
        self.dirty_since = None
        self._state = deepcopy(state)
        self._cursors = {}
        self._generation = 0
        self._serial = 0
        self._editing = False
        self._last_changes = ()
        self._views = {}

    def _project(self, view: View) -> dict:
        # The private cache never escapes. All peers see the same authorized subset here.
        if view not in self._views:
            self._views[view] = self.schema.project(self._state, view)
        return self._views[view]

    def snapshot(self, view: View) -> dict:
        return deepcopy(self._project(view))

    def snapshot_root(self, name: str, view: View):
        """Read one visible root on movement ticks without copying the whole inventory."""
        return deepcopy(self._project(view)[name])

    def has_root(self, name: str) -> bool:
        """Check a feature switch without copying the document on every world tick."""
        return name in self._state

    @property
    def confirmed_revision(self):
        return self.revision - self._queued

    def fork(self):
        """An isolated transaction copy. Never let a storage worker edit live cursors."""
        # A multi-owner transaction can fork its peer before acquiring the
        # database barrier. Its compare-and-swap follows all reserved writes.
        if self._queued:
            self.pending_mirror = True
        draft = Properties(self.guid, self.schema, self.version, self._state,
                           revision=self.revision, entity_id=self.entity_id)
        draft.delivery_revision = self.delivery_revision
        return draft

    def stage_checkpoint(self, change):
        """Validate once on a detached document, then publish to live cursors.

        The worker gets the exact post-kill document. Newer live changes must
        never be included in an earlier operation's transaction or lost on ACK.
        """
        if self._editing or self.entity_id is None:
            raise RuntimeError('Expected an idle bound character')
        self._editing = True
        try:
            data = deepcopy(self._state)
            result = change(data)
            if type(result) is not bytes:
                raise ValueError('Expected a binary response')
            draft = Properties(self.guid, self.schema, self.version, data,
                               revision=self.revision, entity_id=self.entity_id)
            draft.delivery_revision = self.delivery_revision
            self._last_changes = tuple(changes(self._state, draft._state))
            # Both documents replace edited roots instead of mutating them.
            # The constructor already detached them from the caller's data.
            self._state = draft._state.copy()
            self._views.clear()
            self.delivery_revision += 1
            self.revision += 1
            self._queued += 1
            if self.dirty_since is None:
                self.dirty_since = time.monotonic()
            return draft, result
        finally:
            self._editing = False

    def confirm_checkpoint(self, committed):
        """Acknowledge a detached write without replacing newer live data."""
        if (not self._queued or self._editing or committed.entity_id != self.entity_id
                or committed.guid != self.guid or committed.schema is not self.schema
                or committed.version != self.version or committed.revision != self.confirmed_revision + 1
                or committed.delivery_revision > self.delivery_revision):
            raise ValueError('Different or stale checkpoint')
        self._queued -= 1
        if not self._queued:
            self.pending_mirror = False
        if committed.delivery_revision == self.delivery_revision:
            self.dirty_since = None

    def publish(self, committed):
        """Install one durable revision. Existing subscribers keep their last sent views."""
        if (self._editing or self._queued or self.entity_id is None or committed.entity_id != self.entity_id
                or committed.guid != self.guid or committed.schema is not self.schema
                or committed.version != self.version or committed.revision != self.revision + 1
                or committed.delivery_revision != self.delivery_revision + 1):
            raise ValueError('Different or stale committed document')
        self._state = deepcopy(committed._state)
        self._last_changes = committed._last_changes
        self._views.clear()
        self.revision = committed.revision
        self.delivery_revision = committed.delivery_revision
        self.dirty_since = None

    def edit_live(self, roots, mutate):
        """Publish a synchronous, owner-locked edit. The next fork includes it.

        Only copy declared roots. Keep pending deliveries and each viewer's
        baseline intact, including an observer currently awaiting its writer.
        """
        if self._editing:
            raise RuntimeError('Nested edit')
        self._editing = True
        try:
            roots = frozenset(roots)
            before = {k: self._state[k] for k in roots if k in self._state}
            draft = deepcopy(before)
            mutate(draft)
            if not before.keys() <= draft.keys() <= roots:
                raise ValueError('Removed or undeclared live root')
            for k, value in draft.items():
                self.schema.child(k).validate(value, 1)
            changed = {k: value for k, value in draft.items() if k not in before or value != before[k]}
            if not changed:
                return False
            updated = deepcopy(changed)
            delta = tuple(changes(before, draft))
            # Already cached projections may include large, unrelated bags.
            # Re-project just the changed roots with the same visibility rules.
            projections = {view: self.schema._visible(updated, view)
                           for view in self._views if self.schema.allows(view)}
            self._state.update(updated)
            for view, patch in projections.items():
                self._views[view].update(patch)
            self._last_changes = delta
            self.delivery_revision += 1
            if self.dirty_since is None and any(self.schema.child(k).allows(View.STORE) for k in changed):
                self.dirty_since = time.monotonic()
            return True
        finally:
            self._editing = False

    @property
    def dirty_paths(self):
        """Paths of the last committed edit, never an authorization to transmit them."""
        return tuple(c.path for c in self._last_changes)

    @contextmanager
    def edit(self, *, persist=None, record_result=False):
        """One atomic tick or command. Only the persistent view reaches the commit hook."""
        if self.entity_id is not None and persist is None:
            raise RuntimeError('Use the checkpoint store to commit a bound entity')
        if self._editing:
            raise RuntimeError('Nested edit')
        self._editing = True
        try:
            draft = deepcopy(self._state)
            yield draft
            self.schema.validate(draft)
            delta = tuple(changes(self._state, draft))
            if delta or record_result:
                updated = deepcopy(draft)
                if persist is not None:
                    persist(self.version, self.revision, self.revision + 1,
                            self.schema.project(updated, View.STORE))
                self._state = updated
                self._views.clear()
                self.revision += 1
                self.delivery_revision += 1
                self.dirty_since = None
            self._last_changes = delta
        finally:
            self._editing = False

    def join(self, session: str, space_epoch: int, observer_guid: int) -> Audience:
        """Only the world owner grants interest. A new join invalidates the prior generation."""
        self._generation += 1
        who = Audience(session, space_epoch, observer_guid, self.guid, self._generation)
        for previous in list(self._cursors):
            if previous.session == session:
                del self._cursors[previous]
        self._cursors[who] = _Cursor()
        return who

    def leave(self, who):
        self._cursors.pop(who, None)

    def _cursor(self, who):
        if who not in self._cursors:
            raise ValueError('Inactive observation')
        return self._cursors[who]

    def prepare(self, who: Audience) -> Delivery | None:
        """Compare the current projection with this recipient’s last successful batch."""
        cursor = self._cursor(who)
        if cursor.pending is not None:
            raise RuntimeError('Finish or invalidate the pending delivery first')
        revision = self.delivery_revision
        if cursor.inspected == revision:
            return None
        projected = self._project(who.view)
        self._serial += 1
        if cursor.visible is None:
            delivery = Delivery(who, self.version, None, revision,
                                self._serial, deepcopy(projected))
        else:
            delta = tuple(changes(cursor.visible, projected))
            if not delta:
                # Avoid rescanning an invisible edit without changing the sent revision.
                cursor.inspected = revision
                return None
            delivery = Delivery(who, self.version, cursor.revision, revision,
                                self._serial, None, delta)
        cursor.pending = deepcopy(delivery)
        return delivery

    def check_pending(self, delivery: Delivery):
        """Recheck immediately before advancing any stateful wire codec."""
        cursor = self._cursor(delivery.audience)
        if cursor.pending is None or delivery != cursor.pending:
            raise ValueError('Stale or changed delivery')

    def previous_root(self, delivery: Delivery, name):
        """Use this viewer's last sent projection, even across coalesced commits."""
        self.check_pending(delivery)
        visible = self._cursor(delivery.audience).visible
        return deepcopy(visible.get(name)) if visible is not None else None

    def sent(self, delivery: Delivery):
        """Call only after the ordered writer succeeds. This is not a client ACK."""
        self.check_pending(delivery)
        cursor = self._cursor(delivery.audience)
        batch = cursor.pending
        cursor.visible = batch.replay(batch.audience, self.version, cursor.revision, cursor.visible)
        cursor.inspected = cursor.revision = batch.revision
        cursor.pending = None

    def invalidate(self, who: Audience):
        self._cursor(who)
        self._cursors[who] = _Cursor()
