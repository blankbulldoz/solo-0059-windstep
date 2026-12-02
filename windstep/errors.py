class Rejected(Exception):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code = code
        self.status = status

    def describe(self):
        return {'code': self.code, 'message': str(self)}
