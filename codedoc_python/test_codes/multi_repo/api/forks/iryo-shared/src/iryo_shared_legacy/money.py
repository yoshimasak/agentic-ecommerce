class LegacyPrice:
    def __init__(self, yen: int) -> None:
        self.yen = yen

    def label(self) -> str:
        return "旧 " + str(self.yen) + "円"
