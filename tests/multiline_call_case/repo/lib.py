class Builder:
    def start(self) -> "Builder":
        return self

    def add(self, item: str) -> "Builder":
        return self

    def build(self) -> str:
        return ""


def make() -> Builder:
    return Builder()
