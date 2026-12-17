"""Where a name holds one model at one read and another at the next, in forms a type reader may follow in one order only."""
import contextlib

from core.models import Alpha, Beta


def loop_carried():
    pet = Alpha.objects.create()
    for _ in range(2):
        pet.speak()
        pet = Beta.objects.create()


def while_carried():
    pet = Alpha.objects.create()
    count = 0
    while count < 2:
        pet.walk()
        pet = Beta.objects.create()
        count += 1


def insert_front():
    pets = [Alpha.objects.create()]
    pets.insert(0, Beta.objects.create())
    pets[0].speak()


def pop_front():
    pets = [Alpha.objects.create(), Beta.objects.create()]
    pets.pop(0)
    pets[0].speak()


def reversed_list():
    pets = [Alpha.objects.create(), Beta.objects.create()]
    pets.reverse()
    pets[0].speak()
    pets[-1].walk()


def sorted_list():
    pets = [Beta.objects.create(), Alpha.objects.create()]
    pets.sort(key=lambda pet: pet.kind)
    pets[0].speak()


def sliced_list():
    pets = [Alpha.objects.create(), Beta.objects.create()]
    pets[1:][0].speak()
    pets[::-1][0].walk()


def tuple_swap():
    first, second = Alpha.objects.create(), Beta.objects.create()
    first, second = second, first
    first.speak()
    second.walk()


def try_reassign():
    pet = Alpha.objects.create()
    try:
        pet = Beta.objects.create()
        raise ValueError
    except ValueError:
        pet.speak()


def with_reassign():
    pet = Alpha.objects.create()
    with contextlib.suppress(ValueError):
        pet = Beta.objects.create()
    pet.walk()


def conditional(flag):
    pet = Alpha.objects.create()
    if flag:
        pet = Beta.objects.create()
    pet.speak()


def walrus():
    pets = [Alpha.objects.create()]
    if (pet := Beta.objects.create()) and pets:
        pet.speak()


def comprehension_leak():
    pet = Alpha.objects.create()
    names = [pet.walk() for pet in [Beta.objects.create()]]
    pet.speak()
    return names


def closure_late_binding():
    pet = Alpha.objects.create()

    def late():
        return pet.speak()

    pet = Beta.objects.create()
    return late()


def default_argument(pet=None):
    pet = pet or Alpha.objects.create()
    pet.speak()


def default_beta(pet=Beta()):
    pet.walk()


def dictionary_lookup():
    zoo = {"a": Alpha.objects.create(), "b": Beta.objects.create()}
    zoo["b"].speak()
    key = "b"
    zoo[key].walk()
    zoo.update({"a": Beta.objects.create()})
    zoo["a"].speak()


def dictionary_values():
    zoo = {"a": Alpha.objects.create(), "b": Beta.objects.create()}
    for pet in zoo.values():
        pet.speak()
    for _, pet in zoo.items():
        pet.walk()


def zipped():
    for left, right in zip([Alpha.objects.create()], [Beta.objects.create()]):
        left.speak()
        right.walk()


def starred():
    first, *rest = [Alpha.objects.create(), Beta.objects.create()]
    first.speak()
    rest[0].walk()


class Keeper:
    def __init__(self):
        self.pet = Alpha.objects.create()

    def swap(self):
        self.pet = Beta.objects.create()

    def speak(self):
        return self.pet.speak()

    def walk_after_swap(self):
        self.swap()
        return self.pet.walk()


def keeper():
    kept = Keeper()
    kept.speak()
    kept.walk_after_swap()


def global_rebound():
    global shared
    shared = Alpha.objects.create()
    shared.speak()


shared = Beta.objects.create


def for_else():
    pet = Alpha.objects.create()
    for _ in range(0):
        pass
    else:
        pet = Beta.objects.create()
    pet.speak()


def match_case(value):
    pet = Alpha.objects.create()
    match value:
        case 1:
            pet = Beta.objects.create()
    pet.speak()


def controls():
    """Receivers a reader may keep certain: nothing in the text changes what the name holds."""
    pet = Alpha.objects.create()
    pet.speak()
    pet = Beta.objects.create()
    pet.walk()
    for _ in range(2):
        other = Alpha.objects.create()
        other.speak()
        other = Beta.objects.create()
        other.walk()
    for loop_pet in [Alpha.objects.create(), Beta.objects.create()]:
        loop_pet.speak()
        loop_pet = Beta.objects.create()
        loop_pet.walk()
    zoo = [Alpha.objects.create(), Beta.objects.create()]
    zoo[0].speak()
    zoo[1].walk()
    pair = (Alpha.objects.create(), Beta.objects.create())
    pair[0].speak()
    pair[1].walk()
    named = {"a": Alpha.objects.create(), "b": Beta.objects.create()}
    named["a"].speak()
    named["b"].walk()
    kept = Alpha.objects.create()

    def once():
        return kept.speak()

    once()
    first, second = Alpha.objects.create(), Beta.objects.create()
    first.speak()
    second.walk()


def run():
    controls()
    loop_carried()
    while_carried()
    insert_front()
    pop_front()
    reversed_list()
    sorted_list()
    sliced_list()
    tuple_swap()
    try_reassign()
    with_reassign()
    conditional(True)
    conditional(False)
    walrus()
    comprehension_leak()
    closure_late_binding()
    default_argument()
    default_beta()
    dictionary_lookup()
    dictionary_values()
    zipped()
    starred()
    keeper()
    global_rebound()
    for_else()
    match_case(1)
