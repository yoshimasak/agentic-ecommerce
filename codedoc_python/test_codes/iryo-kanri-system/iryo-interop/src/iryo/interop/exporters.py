from abc import ABC, abstractmethod


class Exporter(ABC):
    @abstractmethod
    def export(self, rows: list[str]) -> str: ...

    def header(self) -> str:
        return "患者ID"


class CsvExporter(Exporter):
    def export(self, rows: list[str]) -> str:
        return ",".join([self.header()] + rows)


class XmlExporter(Exporter):
    def export(self, rows: list[str]) -> str:
        return "<rows>" + "".join("<r>" + r + "</r>" for r in rows) + "</rows>"


def export_all(exporter: Exporter, rows: list[str]) -> str:
    return exporter.export(rows)
