"""Creation operations have their own type numbers, independent of RPC tuples."""
import unittest

from hjyy.protocol.area_props import assignments
from hjyy.protocol.prop_codec import Float32, encode
from tests.simulator.protocol import read_area_fields


class TypedAssignments(unittest.TestCase):
    def test_root_and_nested_types(self):
        values = {'i': 0, 'f': 0.125, 's': b'\xff', 'l': [], 'd': {}}
        fields = assignments({**values, 'group': values})
        self.assertEqual([it.oper for it in fields], [6, 7, 8, 9, 10, 10])
        self.assertEqual([it.oper for it in fields[-1].dict.item], [34, 35, 36, 37, 38])
        self.assertEqual(read_area_fields(fields), {**values, 'group': values})

    def test_lists_nested_maps_and_integer_keys(self):
        fields = assignments({'list': [1, Float32(0.5), '甲', [], {4: [b'x']}]})
        children = fields[0].dict.item
        self.assertEqual([it.oper for it in children], [34, 35, 36, 37, 38])
        self.assertTrue(children[1].value.HasField('fvalue'))
        self.assertEqual(read_area_fields(fields), {'list': [1, 0.5, '甲'.encode(), [], {4: [b'x']}]})

    def test_reject_rpc_dictionary_as_snapshot(self):
        fields = encode({'hostnum': 1001, 'base': {'level': 1}}).dict.item
        with self.assertRaises(AssertionError):
            read_area_fields(fields)
        with self.assertRaises(AssertionError):
            read_area_fields(encode({'attr': {'HP': 100}}).dict.item)

    def test_reject_invalid_type_and_key(self):
        for data in ([], {'x': None}, {'x': [float('inf')]}, {'x': {0.5: 'a'}},
                     {'x': {'a': 2, b'a': 3}}, {'x': {None: 1}}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                assignments(data)
