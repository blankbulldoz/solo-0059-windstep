class Rejected(Exception):
    def __init__(self, code, message, status=409, extra=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.extra = extra or {}

    def describe(self):
        return {'code': self.code, 'message': str(self), **self.extra}
