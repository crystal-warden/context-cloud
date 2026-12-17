from shop.models import Dog, Odd, Pet, Routed, through


def run():
    pet, dog = Pet(), Dog()
    return pet.talk() + dog.talk() + through(pet) + Odd().talk() + Routed().route() + pet.show_state()
