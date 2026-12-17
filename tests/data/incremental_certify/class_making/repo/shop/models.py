from django.db.models import Model


def make_field(**options):
    return options


class Pet(Model):
    state = make_field(choices=[("a", "A")])

    def get_state_display(self):
        return "Pet"

    def show_state(self):
        return self.get_state_display()

    def speak(self):
        return "Pet"

    def talk(self):
        return self.speak()


class Dog(Pet):
    def speak(self):
        return "Dog"


Odd = type("Odd", (Dog,), {"fetch": len})


class Router(type):
    def __new__(mcs, name, bases, attrs):
        return super().__new__(mcs, name, bases, attrs)


class Routed(metaclass=Router):
    def route(self):
        return self.target()

    def target(self):
        return 1


def through(pet: Pet):
    return pet.speak() + pet.get_state_display()
