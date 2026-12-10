import logging


class RedactGoogleCallbackQuery(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5 or not isinstance(args[2], str):
            return True

        path, separator, _ = args[2].partition("?")
        if separator and path.rstrip("/") == "/auth/google/callback":
            record.args = (*args[:2], path, *args[3:])

        return True