class Lot:
    def held(self, threshold):
        return self.units >= threshold


class Pallet:
    def held(self):
        return True
