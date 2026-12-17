from parts import Alpha, Beta


class BaseView:
    def get_object(self):
        return Alpha()

    def render(self):
        return self.get_object().label()


class BetaView(BaseView):
    def get_object(self):
        return Beta()


class Holder:
    def __init__(self):
        self.pet = Alpha()

    def swap(self, other):
        self.pet = other

    def run(self):
        return self.pet.label()


class Steady:
    def __init__(self):
        self.pet = Alpha()

    def run(self):
        return self.pet.label()


class Detail:
    object = None

    def get(self):
        self.object = Alpha()
        return self.object.label()


class BetaDetail(Detail):
    def get(self):
        self.object = Beta()
        return self.object.label()


def outside(holder, other):
    holder.pet = other


BetaView().render()
Holder().run()
Steady().run()
BetaDetail().get()
