def shared_logger_name() -> str:
    from iryo_shared.log import Logger

    return Logger("ツール").name
