"""A call on an object that a name, a container position or a constructor gives, in the cases where the program's order
is not the text's (contextcloud/receiverflow.py and `store._Rules.through_receiver_flow`, `through_constructed`).

Each case is a small workspace written here. Two classes bind `speak` and `walk`, so a wrong receiver would run the other
class's method, and a call is unknown only in that case. The cases that must stay certain are listed with them.
"""
import sqlite3

import pytest

from contextcloud import incremental, receiverflow, store as store_module
from contextcloud.indexer import Indexer
from contextcloud.store import Store

PETS = ("class Cat:\n    def speak(self):\n        return 'cat'\n\n    def walk(self):\n        return 'cat walks'\n\n\n"
        "class Dog:\n    def speak(self):\n        return 'dog'\n\n    def walk(self):\n        return 'dog walks'\n\n\n"
        "class Bird:\n    def fly(self):\n        return 'bird'\n")
HEAD = "from pets import Bird, Cat, Dog\n\n\n"


def index(tmp_path, body, extra=None):
    root = tmp_path / "ws"
    root.mkdir(parents=True, exist_ok=True)
    (root / "pets.py").write_text(PETS)
    (root / "main.py").write_text(HEAD + body)
    for name, text in (extra or {}).items():
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.row_factory = sqlite3.Row
    return store


def rows(store, name):
    return [dict(r) for r in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = 'main.py' AND name = ? ORDER BY line", (name,))]


def rows_like(store, start):
    return [dict(r) for r in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = 'main.py' AND name LIKE ? ORDER BY line",
        (start + "%",))]


def unknown_by_receiver(row):
    return row["resolution"] == "unknown" and row["note"].startswith("receiver:")


def one(tmp_path, body, name="pet.speak"):
    found = rows(index(tmp_path, body), name)
    assert len(found) == 1, found
    return found[0]


def test_a_name_bound_again_later_in_a_loop_is_not_certain(tmp_path):
    row = one(tmp_path, "def f():\n    pet = Cat()\n    for _ in range(2):\n        pet.speak()\n        pet = Dog()\n")
    assert unknown_by_receiver(row), row
    assert "bound again at line" in row["note"] and "pets.Dog binds speak" in row["note"], row["note"]


def test_a_while_loop_carries_a_name_too(tmp_path):
    row = one(tmp_path, "def f():\n    pet = Cat()\n    count = 0\n    while count < 2:\n        pet.speak()\n"
                        "        pet = Dog()\n        count += 1\n")
    assert unknown_by_receiver(row), row


def test_a_name_bound_before_the_call_in_every_pass_stays_certain(tmp_path):
    row = one(tmp_path, "def f():\n    for _ in range(2):\n        pet = Cat()\n        pet.speak()\n        pet = Dog()\n")
    assert row["resolution"] == "semantic" and row["target"] == "pets.Cat.speak", row


def test_the_loops_own_target_is_rebound_by_the_loop(tmp_path):
    row = one(tmp_path, "def f():\n    for pet in [Cat(), Cat()]:\n        pet.speak()\n        pet = Dog()\n")
    assert not unknown_by_receiver(row), row


def test_a_name_bound_again_outside_a_loop_stays_certain(tmp_path):
    first, second = rows(index(tmp_path, "def f():\n    pet = Cat()\n    pet.speak()\n    pet = Dog()\n    pet.speak()\n"),
                         "pet.speak")
    assert first["target"] == "pets.Cat.speak" and second["target"] == "pets.Dog.speak"
    assert first["resolution"] == second["resolution"] == "semantic"


def test_a_name_read_in_a_nested_function_that_the_function_binds_twice_is_not_certain(tmp_path):
    row = one(tmp_path, "def f():\n    pet = Cat()\n\n    def read():\n        return pet.speak()\n\n    pet = Dog()\n"
                        "    return read()\n")
    assert unknown_by_receiver(row) and "nested function" in row["note"], row


def test_a_name_bound_once_and_read_in_a_nested_function_stays_certain(tmp_path):
    row = one(tmp_path, "def f():\n    pet = Cat()\n\n    def read():\n        return pet.speak()\n\n    return read()\n")
    assert row["resolution"] == "semantic", row


@pytest.mark.parametrize("body", [
    "pets = [Cat()]\n    pets.insert(0, Dog())\n    pets[0].speak()",
    "pets = [Cat(), Dog()]\n    pets.pop(0)\n    pets[0].speak()",
    "pets = [Cat(), Dog()]\n    pets.reverse()\n    pets[0].speak()",
    "pets = [Cat(), Dog()]\n    pets[0] = Dog()\n    pets[0].speak()",
    "pets = [Cat(), Dog()]\n    pets += [Dog()]\n    pets[0].speak()",
    "pets = [Cat(), Dog()]\n    shuffle(pets)\n    pets[0].speak()",
    "pets = [Cat(), Dog()]\n    pets[-1].speak()",
    "pets = [Cat(), Dog()]\n    pets[1:][0].speak()",
    "pets = [Cat(), Dog()]\n    pets = pets[::-1]\n    pets[0].speak()",
    "pets = [Cat(), Dog()]\n    pets = sorted(pets)\n    pets[0].speak()",
    "pets = {'a': Cat(), 'b': Dog()}\n    pets.update({'a': Dog()})\n    pets['a'].speak()",
])
def test_a_position_of_a_container_the_program_reorders_or_changes_is_not_certain(tmp_path, body):
    store = index(tmp_path, "def f():\n    " + body + "\n")
    found = [r for r in rows_like(store, "pets[") if r["name"].endswith(".speak")]
    assert len(found) == 1 and found[0]["resolution"] != "semantic", found
    assert any(attribute == "speak" for _line, attribute in reading("def f():\n    " + body + "\n"))


@pytest.mark.parametrize("body, name", [
    ("pets = [Cat(), Dog()]\n    pets[0].speak()", "pets[0].speak"),
    ("pets = (Cat(), Dog())\n    pets[1].speak()", "pets[1].speak"),
    ("pets = {'a': Cat(), 'b': Dog()}\n    pets['b'].speak()", "pets['b'].speak"),
    ("pets = [Cat(), Dog()]\n    print(len(pets), sorted(pets))\n    pets[1].speak()", "pets[1].speak"),
])
def test_a_position_of_a_container_nothing_changes_stays_certain(tmp_path, body, name):
    found = rows(index(tmp_path, "def f():\n    " + body + "\n"), name)
    assert len(found) == 1 and found[0]["resolution"] == "semantic", found
    assert reading("def f():\n    " + body + "\n") == {}


def reading(text):
    import ast
    return receiverflow.FileReader(ast.parse(text)).found


@pytest.mark.parametrize("body", [
    "pet = max([Cat(), Dog()], key=id)",
    "pet = next(iter([Cat(), Dog()]))",
    "pet = min(list([Cat(), Dog()]), key=id)",
    "pet = random.choice((Cat(), Dog()))",
    "pet = {'a': Cat(), 'b': Dog()}.get('a')",
    "pet = Cat() or Dog()",
    "pet = Cat() if flag else Dog()",
])
def test_an_element_chosen_when_the_program_runs_is_read_as_a_reason(body):
    found = reading("def f(flag=True):\n    " + body + "\n    pet.speak()\n")
    assert (3, "speak") in found, found


@pytest.mark.parametrize("body", [
    "pet = max([Cat()], key=id)",
    "pet = Cat()",
])
def test_one_value_is_not_a_reason(body):
    assert reading("def f(cats):\n    " + body + "\n    pet.speak()\n") == {}


@pytest.mark.parametrize("body", [
    "pet = max(cats, key=id)",
    "pet = cats[0]",
    "pet = next(iter(cats))",
])
def test_a_position_or_pick_of_a_container_that_is_a_parameter_is_a_reason(body):
    assert any(attribute == "speak" for _line, attribute in reading("def f(cats):\n    " + body + "\n    pet.speak()\n"))


def test_an_element_picked_from_a_display_is_not_certain_when_jedi_names_one_class(tmp_path):
    row = one(tmp_path, "def f():\n    pet = Cat() or Dog()\n    pet.speak()\n")
    assert unknown_by_receiver(row), row


@pytest.mark.parametrize("body", [
    "pet: Cat = Dog()\n    pet.speak()",
    "pet = cast(Cat, Dog())\n    pet.speak()",
    "pet: Cat = Dog()\n    pet.speak()\n    pet.walk()",
])
def test_a_declaration_the_text_contradicts_is_not_certain(tmp_path, body):
    from_import = "from typing import cast\n\n\n"
    store = index(tmp_path, from_import + "def f():\n    " + body + "\n")
    first = rows(store, "pet.speak")[0]
    assert unknown_by_receiver(first) and "pets.Dog" in first["note"], first


@pytest.mark.parametrize("body", [
    "pet: Cat = Cat()\n    pet.speak()",
    "pet = cast(Cat, Cat())\n    pet.speak()",
    "pet: Cat = Kitten()\n    pet.speak()",
])
def test_a_declaration_the_text_does_not_contradict_stays_certain(tmp_path, body):
    extra = {"pets.py": PETS + "\n\nclass Kitten(Cat):\n    pass\n"}
    head = "from typing import cast\nfrom pets import Kitten\n\n\ndef make():\n    return Dog()\n\n\n"
    store = index(tmp_path, head + "def f():\n    " + body + "\n", extra)
    assert rows(store, "pet.speak")[0]["resolution"] == "semantic", rows(store, "pet.speak")[0]


@pytest.mark.parametrize("body, name", [
    ("def f(self):\n        return self.pets[0].speak()", "self.pets[0].speak"),
    ("def f(self):\n        return self.pets[i].speak()", "self.pets[i].speak"),
    ("def f(self):\n        return self.pets.pop().speak()", "self.pets.pop().speak"),
    ("def f(self):\n        return next(iter(self.pets)).speak()", "next(iter(self.pets)).speak"),
    ("def f(self):\n        return max(self.pets).speak()", "max(self.pets).speak"),
])
def test_a_position_of_a_container_held_in_an_attribute_is_not_certain(tmp_path, body, name):
    text = ("class Keeper:\n    def __init__(self):\n        self.pets = [Cat()]\n\n    def add(self, pet):\n"
            "        self.pets.insert(0, pet)\n\n    " + body + "\n")
    found = [r for r in rows_like(index(tmp_path, text), name.split("(")[0] if "(" in name else name[:9])
             if r["name"] == name]
    assert len(found) == 1 and found[0]["resolution"] != "semantic", found
    assert any(attribute == "speak" for _line, attribute in reading(text)), reading(text)


@pytest.mark.parametrize("body", [
    "def f(pets):\n    return pets[0].speak()",
    "def f():\n    return Cat.make_all()[0].speak()",
    "def f():\n    pets = list(load())\n    return pets[0].speak()",
])
def test_a_position_of_a_container_that_is_a_parameter_or_a_result_is_not_certain_by_the_reading(body):
    assert any(attribute == "speak" for _line, attribute in reading(body + "\n")), reading(body)


def test_a_display_the_scope_owns_and_nothing_changes_stays_certain_by_the_reading():
    text = "def f():\n    pets = [Cat(), Dog()]\n    a = pets[0].speak()\n    b = pets[1].speak()\n    c = pets[0].walk()\n"
    assert reading(text) == {}


def test_a_position_of_a_container_an_attribute_holds_is_not_certain_though_no_other_class_binds_the_name(tmp_path):
    # an object of a class outside the repository may bind the name too, and nothing shows the container holds only Bird
    text = ("class Keeper:\n    def __init__(self):\n        self.birds = [Bird()]\n\n    def f(self):\n"
            "        return self.birds[0].fly()\n")
    found = rows(index(tmp_path, text), "self.birds[0].fly")
    assert len(found) == 1 and found[0]["resolution"] == "unknown", found


def test_a_method_no_other_class_binds_stays_certain_whatever_the_flow(tmp_path):
    row = one(tmp_path, "def f():\n    bird = Bird()\n    for _ in range(2):\n        bird.fly()\n        bird = Bird()\n",
              "bird.fly")
    assert row["resolution"] == "semantic", row


def test_a_class_that_builds_its_object_in_new_is_not_certain(tmp_path):
    files = {"pets.py": PETS + "\n\nclass Odd:\n    def __new__(cls):\n        return Dog()\n\n    def speak(self):\n"
                              "        return 'odd'\n"}
    store = index(tmp_path, "from pets import Odd\n\n\ndef f():\n    Odd().speak()\n", files)
    row = rows(store, "Odd().speak")[0]
    assert unknown_by_receiver(row) and "__new__" in row["note"], row


def test_a_class_with_a_metaclass_that_binds_call_is_not_certain_and_a_class_without_one_is(tmp_path):
    files = {"pets.py": PETS + "\n\nclass Making(type):\n    def __call__(cls, *args):\n        return Dog()\n\n\n"
                              "class Odd(metaclass=Making):\n    def speak(self):\n        return 'odd'\n"}
    store = index(tmp_path, "from pets import Cat, Odd\n\n\ndef f():\n    Odd().speak()\n    Cat().speak()\n", files)
    assert unknown_by_receiver(rows(store, "Odd().speak")[0])
    assert rows(store, "Cat().speak")[0]["resolution"] == "semantic"


def test_a_file_that_does_not_parse_leaves_its_calls_as_they_were(tmp_path):
    store = index(tmp_path, "def f(:\n")
    assert rows(store, "pet.speak") == []


def test_the_reading_is_kept_by_the_text_and_read_again_when_it_changes(tmp_path):
    store = index(tmp_path, "def f():\n    pet = Cat()\n    pet.speak()\n")
    reader = receiverflow.ReceiverFlow(store.db, "saved")
    assert reader.risk("main.py", 6, "speak") is None
    (tmp_path / "ws" / "main.py").write_text(
        HEAD + "def f():\n    pet = Cat()\n    for _ in range(2):\n        pet.speak()\n        pet = Dog()\n")
    assert "bound again" in reader.risk("main.py", 7, "speak")


def test_incremental_certification_gives_the_full_answers_when_the_other_class_goes_and_comes(tmp_path):
    store = index(tmp_path, "def f():\n    pet = Cat()\n    for _ in range(2):\n        pet.speak()\n        pet = Cat()\n")
    row = rows(store, "pet.speak")[0]
    assert unknown_by_receiver(row)
    pets = tmp_path / "ws" / "pets.py"
    pets.write_text(PETS.replace("class Dog:\n    def speak(self):\n        return 'dog'\n\n    def walk",
                                 "class Dog:\n    def hear(self):\n        return 'dog'\n\n    def walk"))
    Indexer(tmp_path / "ws", store).index_all()
    store.db.row_factory = sqlite3.Row
    assert rows(store, "pet.speak")[0]["resolution"] == "semantic"
    pets.write_text(PETS)
    Indexer(tmp_path / "ws", store).index_all()
    assert unknown_by_receiver(rows(store, "pet.speak")[0])
