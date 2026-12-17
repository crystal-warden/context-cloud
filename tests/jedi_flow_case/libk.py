"""A module whose attribute `K` another module rebinds, so a call of `libk.K()` may make another class."""
import animals

K = animals.Alpha
