from __future__ import annotations


class Ward:
    def __init__(self, name: str) -> None:
        self.name = name
        self.beds = 40

    @classmethod
    def open(cls, name: str) -> Ward:
        return cls(name)


class IntensiveWard(Ward):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.beds = 8
