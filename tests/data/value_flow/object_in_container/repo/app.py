from dataclasses import dataclass

def charge():
    return 1

def refund():
    return 2

def audit():
    return 3

@dataclass
class Route:
    name: str
    callback: object

class Router:
    def __init__(self):
        self.routes = []

    def add(self, name, fn):
        self.routes.append(Route(name, fn))

    def dispatch(self, name):
        for route in self.routes:
            if route.name == name:
                return route.callback()  # CALL

def main():
    router = Router()
    router.add("charge", charge)
    router.add("refund", refund)
    return router.dispatch("refund")

main()
