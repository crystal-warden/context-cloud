class QuerySet:
    def __init__(self, model=None):
        self.model = model
        self.rows = []

    def create(self, **fields):
        row = self.model(**fields)
        self.rows.append(row)
        return row

    def filter(self, **fields):
        return self

    def all(self):
        return self
