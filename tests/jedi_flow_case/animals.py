"""Two unrelated classes that bind the same method names, so a receiver typed as the wrong one runs the other's method."""


class Alpha:
    def speak(self):
        return "Alpha"


class Beta:
    def speak(self):
        return "Beta"


class Gamma(Alpha):
    """Below Alpha and running Alpha's own `speak`."""
