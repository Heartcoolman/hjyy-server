-- TW guild_components/imp_guild_bank.py:19-51,165-215,251-262.
-- Visible slots group by owner + template. Lots keep private stack/gear data.
CREATE TABLE IF NOT EXISTS p12_guild_banks (
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    kind INTEGER NOT NULL, capacity INTEGER NOT NULL CHECK(capacity > 0),
    fetch_level INTEGER NOT NULL DEFAULT 0, dkp INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(gid,kind)
);
CREATE TABLE IF NOT EXISTS p12_bank_mail_template (
    template INTEGER PRIMARY KEY, sender TEXT NOT NULL, npc INTEGER NOT NULL,
    title TEXT NOT NULL, content TEXT NOT NULL, etype INTEGER NOT NULL,
    log_limit INTEGER NOT NULL CHECK(log_limit>0)
);
CREATE TABLE IF NOT EXISTS p12_bank_lots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, gid BLOB NOT NULL, kind INTEGER NOT NULL,
    owner BLOB NOT NULL CHECK(length(owner)=12), item INTEGER NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity>0), original TEXT NOT NULL,
    template INTEGER NOT NULL REFERENCES p12_bank_mail_template(template),
    FOREIGN KEY(gid,kind) REFERENCES p12_guild_banks(gid,kind) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS p12_bank_slot ON p12_bank_lots(gid,kind,owner,item);
CREATE TABLE IF NOT EXISTS p12_bank_events (
    id INTEGER PRIMARY KEY, gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK(action IN ('set','get')), nickname TEXT NOT NULL,
    item INTEGER NOT NULL, quantity INTEGER NOT NULL, at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS p12_bank_event_recent ON p12_bank_events(gid,action,id);
-- guild_bank_consts.py:5, npc_emails[4339]. SERVER_DRAFT_POLICY: keep one
-- non-expiring, original-instance attachment per lot when a member leaves.
-- The existing kick, quit and disband operations all delete membership rows.
CREATE TRIGGER IF NOT EXISTS p12_bank_departure BEFORE DELETE ON guild_members
BEGIN
    INSERT INTO character_emails(eid,character_id,etype,template_no,sender,sender_npc,
        title,content,reward_json,created_at,expire_at,source,idempotency_key)
    SELECT lower(hex(randomblob(16))),lower(hex(l.owner)),t.etype,t.template,t.sender,t.npc,
        t.title,t.content,printf('{"stuffs":[[%d,%d]],"lots":[[%d,%s]]}',
            l.item,l.quantity,l.quantity,l.original),strftime('%s','now'),-1,'p12_guild_bank',
        'p12-bank-exit-' || l.id
    FROM p12_bank_lots l JOIN p12_bank_mail_template t ON t.template=l.template
    WHERE l.gid=OLD.gid AND l.owner=OLD.pid;
    INSERT INTO p12_bank_events(gid,action,nickname,item,quantity,at)
    SELECT OLD.gid,'get',a.nickname,l.item,sum(l.quantity),strftime('%s','now')
    FROM p12_bank_lots l JOIN avatars a ON a.id=l.owner
    WHERE l.gid=OLD.gid AND l.owner=OLD.pid GROUP BY l.item;
    DELETE FROM p12_bank_events WHERE id IN (
        SELECT id FROM p12_bank_events WHERE gid=OLD.gid AND action='get'
        ORDER BY id DESC LIMIT -1 OFFSET (SELECT coalesce(max(log_limit),0) FROM p12_bank_mail_template)
    );
    DELETE FROM p12_bank_lots WHERE gid=OLD.gid AND owner=OLD.pid;
END;

-- avatar/guild.py:5598-5749. Directed entries for applications and enemies.
-- Alliances are reciprocal and have the same creation/cancellation timestamp.
CREATE TABLE IF NOT EXISTS p12_guild_relations (
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    peer BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('request','ally','rival')), by_pid BLOB NOT NULL,
    since INTEGER NOT NULL, canceled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(gid,peer,kind), CHECK(gid<>peer)
);
CREATE INDEX IF NOT EXISTS p12_guild_relations_peer ON p12_guild_relations(peer,kind,canceled);
CREATE TABLE IF NOT EXISTS p12_guild_avoid (
    gid BLOB PRIMARY KEY REFERENCES guilds(gid) ON DELETE CASCADE,
    started INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS p12_alliance_help (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    ally BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    side BLOB NOT NULL, invited INTEGER NOT NULL, accepted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(war,ally)
);
CREATE TABLE IF NOT EXISTS p12_war_skills (
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    skill INTEGER NOT NULL, guest INTEGER NOT NULL, level INTEGER NOT NULL,
    used INTEGER NOT NULL, war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    PRIMARY KEY(gid,skill)
);
-- Commander and purchases belong to one side of one local battle.
CREATE TABLE IF NOT EXISTS p12_force_state (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    data TEXT NOT NULL, PRIMARY KEY(war,gid)
);
-- friend_service.py:474-486,1192; enemy status is directional.
CREATE TABLE IF NOT EXISTS p12_friend_enemies (
    pid BLOB NOT NULL, peer BLOB NOT NULL, hostnum INTEGER NOT NULL,
    PRIMARY KEY(pid,peer), CHECK(pid<>peer AND length(pid)=12 AND length(peer)=12)
);
