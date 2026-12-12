# incremental_update: judgment calls

- Step 1 (saved): `orders.checkout` calls `payments.charge`. `payments.refund` exists from the start so
  it is on disk when step 3 needs it.
- Step 2 (saved): both files change; every fact naming `payments.charge` (its definition, its
  parameter, the import, the call, any reference) must be gone, and the import local name `charge` too.
- Step 3 (working): only the unsaved buffer of orders.py changes. The listed facts are the complete
  facts of the working view: payments.py as saved in step 2, orders.py as the buffer. In that view the
  new import and the call on line 7 resolve semantically to `payments.refund`, because refund exists in
  payments.py on disk. `checkout` moves to line 5 in the buffer. The saved tier keeps exactly the step
  2 facts (no refund call, checkout on line 4).
- Step 4 (saved): only payments.py changes (bill deleted). The step 3 buffer was never saved, so the
  saved orders.py is the step 2 text: line 1 imports `bill`, line 5 calls `bill(total)`. The call's
  callee is null, unknown. The import's target is also null, unknown: `payments.bill` no longer names a
  symbol (the import would raise ImportError), so the absent list also forbids an import fact
  targeting `payments.bill`.
- If the indexer still holds the step 3 buffer in its working tier, those buffer facts depend on
  payments.py and must be rebuilt too: the buffer's `bill` call becomes unknown, so the absent list
  holds whatever the working tier contains.
- The absent lists cannot say "absent in the saved tier only" (facts carry no tier field), so step 3
  asserts nothing about the refund call being absent from the saved tier; that is left to the
  scorer's tier handling.
- Step 4's `working` block (A5, written 2026-10-29 from the code, before the indexer re-resolved buffers):
  the step 3 buffer seen against payments.py as now saved. `bill` no longer exists, so the buffer's
  import of it on line 1 and its call on line 6 are unknown; `refund` still resolves on lines 2 and 7;
  `checkout` stays on line 5 of the buffer. Nothing may name `payments.bill`.
