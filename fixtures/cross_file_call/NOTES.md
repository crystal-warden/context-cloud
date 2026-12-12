# cross_file_call: judgment calls

- `c.add(total)` (orders.py:10) is semantic, callee `cart.Cart.add`. `c` is bound once, on the line
  before, to the result of `Cart()`; `Cart` defines no `__new__` and no metaclass, so the object is a
  `Cart`, and nothing in the repository rebinds `Cart.add`.
- `Cart()` (orders.py:9) is a call to the class, callee `cart.Cart`, as the task brief specifies.
- `payments.charge(total)` through `import payments` and `charge(total)` through the from import both
  resolve to `payments.charge`. Treating an imported name as certain assumes no other module rebinds
  `orders.charge` or `payments.charge` at run time; nothing in the repository does, and the format's
  own example (checkout calls charge) makes the same assumption.
- `self` is listed as a parameter of `cart.Cart.add`; the method is `symbol_kind` method, the class
  `class`. Imported names (`charge`, `payments`, `Cart`) are `imports` facts, not `defines`.
- Imports carry `"resolution": "semantic"` alongside the target, for uniformity with the other
  relationship kinds; the format table does not list the field for imports.
