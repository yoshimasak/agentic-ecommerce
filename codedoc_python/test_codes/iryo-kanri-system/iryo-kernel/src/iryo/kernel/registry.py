from typing import Any


class PluginMeta(type):
    created: list[str] = []

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        instance = super().__call__(*args, **kwargs)
        PluginMeta.created.append(cls.__name__)
        return instance


class ExportPlugin(metaclass=PluginMeta):
    def __init__(self, name: str = "csv") -> None:
        self.name = name

    def describe(self) -> str:
        return "出力プラグイン " + self.name
