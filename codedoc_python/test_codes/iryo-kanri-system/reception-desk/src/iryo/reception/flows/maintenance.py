import colorsys
import datetime
import itertools
import json
import os.path

from iryo.domain.documents import ControlledPrescription, Document, Prescription
from iryo.domain.party import InsuredParty
from iryo.domain.visit import VisitStatus, VitalSign
from iryo.domain.wards import IntensiveWard, Ward
from iryo.kernel import checksum
from iryo.kernel.compat import PathIndex
from iryo.kernel.escaping import escape_label
from iryo.kernel.osenv import batched, describe_process, home_dir
from iryo.kernel.registry import ExportPlugin
from iryo.kernel.textfmt import format_yen
from iryo.scheduling.clockuse import stamp


def build(kind: type[Prescription], drug: str) -> Prescription:
    return kind(drug, 14)


def run() -> list[str]:
    plugin = ExportPlugin("csv")
    karte = Document("karte")
    insured = InsuredParty("協会けんぽ")
    status = VisitStatus("booked")
    sign = VitalSign("体温", 36)
    rx = Prescription("アモキシシリン", 7)
    strong = ControlledPrescription("モルヒネ", 3)
    index = PathIndex()
    return [
        plugin.describe(),
        type(karte).__name__,
        insured.card_label(),
        status.label(),
        sign.describe(),
        rx.renewed().label(),
        strong.copied().label(),
        build(ControlledPrescription, "フェンタニル").label(),
        Ward.open("東病棟").name,
        IntensiveWard.open("ICU").name,
        str(checksum(b"iryo")),
        format_yen(4340),
        str(index.walk("/srv")),
        escape_label("<診察>"),
        describe_process(),
        home_dir(),
        str(batched([1, 2, 3, 4], 2)),
        stamp(),
        colorsys.rgb_to_hls(0.2, 0.4, 0.4),
        json.dumps({"患者": 1}, ensure_ascii=False),
        os.path.join("karte", "2026"),
        str(datetime.date(2026, 10, 6)),
        str(list(itertools.batched([1, 2, 3], 2))),
    ]
