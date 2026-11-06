import socketserver


class AccessLogMixin:
    def __init__(self, *args: object, **kwargs: object) -> None:
        self.access: list[str] = []
        super().__init__(*args, **kwargs)

    def summary(self) -> str:
        return ",".join(getattr(self, "access", ["記録なし"]))


class AuditedHandler(socketserver.BaseRequestHandler, AccessLogMixin):
    def handle(self) -> None:
        self.handled = "監査 " + repr(self.request)


class PortalHandler(AccessLogMixin, socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.access.append("ポータル " + repr(self.request))


class PortalError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__("ポータルエラー " + code)
        self.code = code
