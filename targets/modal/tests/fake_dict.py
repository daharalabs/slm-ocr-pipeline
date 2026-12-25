"""A stand-in for ``modal.Dict`` that behaves as 1.7.1's does (``modal/dict.py``).

``put`` answers whether it wrote, which ``skip_if_exists`` can prevent; ``get``
answers its default for a key that is not there; ``pop`` raises ``KeyError``
for one when it is given no default; and an operation on the real Dict that
fails raises one of ``modal.exception``, or what the client's transport raised,
which it does not always turn into one of those. It is stricter in one way: it refuses a
value that is not a ``str`` or ``bytes``, which the target never stores (C174),
though the real Dict would pickle it.
"""

from collections.abc import Callable, Iterator

_NO_DEFAULT = object()


class FakeDict:
    def __init__(self) -> None:
        self.values: dict[str, str | bytes] = {}
        # The keys read, written and popped, in order.
        self.read: list[str] = []
        self.written: list[str] = []
        self.popped: list[str] = []
        # What every operation raises, if anything.
        self.failure: Exception | None = None
        # Called before a value is stored, and before one is looked up.
        self.before_put: Callable[[str], None] = lambda key: None
        self.before_get: Callable[[str], None] = lambda key: None

    def _fail(self) -> None:
        if self.failure is not None:
            raise self.failure

    def get(self, key: str, default: object = None) -> object:
        self._fail()
        self.before_get(key)
        self.read.append(key)
        return self.values.get(key, default)

    def put(self, key: str, value: object, *, skip_if_exists: bool = False) -> bool:
        self._fail()
        if not isinstance(value, str | bytes):
            raise TypeError(f"{type(value).__name__} stored under {key}")
        self.before_put(key)
        if skip_if_exists and key in self.values:
            return False
        self.values[key] = value
        self.written.append(key)
        return True

    def pop(self, key: str, default: object = _NO_DEFAULT) -> object:
        self._fail()
        self.popped.append(key)
        if key in self.values:
            return self.values.pop(key)
        if default is _NO_DEFAULT:
            raise KeyError(f"{key} not in dict")
        return default

    def keys(self) -> Iterator[object]:
        self._fail()
        yield from list(self.values)
