"""node_writes: a value is written only when it differs from what is there."""
from blender_ogc3dtiles.node_writes import differs, put


def test_numbers_within_single_precision_are_the_same():
    import struct
    as_float32 = struct.unpack("f", struct.pack("f", 0.1))[0]      # what a socket gives back
    assert not differs(as_float32, 0.1)
    assert differs(0.1, 0.1001)
    assert not differs(0.0, 0.0)
    assert differs(0.0, 1e-6)
    big = struct.unpack("f", struct.pack("f", 1234567.891))[0]     # single precision keeps 7 digits
    assert not differs(big, 1234567.891)
    assert differs(1e6, 1e6 + 1.0)                                  # a metre in a thousand kilometres


def test_booleans_and_integers():
    assert differs(True, False)
    assert not differs(1, True)
    assert not differs(3, 3)
    assert differs(3, 4)


def test_sequences_element_by_element():
    assert not differs((0.0, 0.0, 1.0), [0.0, 0.0, 1.0])
    assert differs((0.0, 0.0, 1.0), (0.0, 0.1, 1.0))
    assert differs((0.0, 0.0), (0.0, 0.0, 0.0))
    assert differs(5.0, (5.0,))


def test_text_none_and_other_values():
    assert differs("a", "b")
    assert not differs("a", "a")
    assert differs(None, 1.0)
    assert differs(1.0, None)
    marker = object()
    assert not differs(marker, marker)
    assert differs(marker, object())


def test_a_value_that_cannot_be_read_as_a_number_is_written():
    assert differs("text", 1.0)


class _Socket:
    def __init__(self, value):
        self._value = value
        self.writes = 0

    @property
    def default_value(self):
        return self._value

    @default_value.setter
    def default_value(self, v):
        self._value = v
        self.writes += 1


def test_put_writes_once():
    s = _Socket(0.25)
    assert not put(s, "default_value", 0.25)
    assert s.writes == 0
    assert put(s, "default_value", 0.5)
    assert s.writes == 1
    assert not put(s, "default_value", 0.5)
    assert s.writes == 1


def test_put_a_vector():
    s = _Socket((0.0, 0.0, 1.0))
    assert not put(s, "default_value", (0.0, 0.0, 1.0))
    assert put(s, "default_value", (0.0, 1.0, 0.0))
    assert s.writes == 1


def test_signature_follows_the_values():
    from blender_ogc3dtiles.node_writes import signature
    a = [0.0, 0.5, 1.0, 1.0] * 4
    assert signature(a) == signature(list(a)) == signature(tuple(a))
    b = list(a)
    b[5] = 0.25
    assert signature(a) != signature(b)
    assert signature([]) != signature([0.0])
