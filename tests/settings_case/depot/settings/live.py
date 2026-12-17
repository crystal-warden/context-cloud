from .base import *

INSTALLED_APPS += ["depot.extras"]
MIDDLEWARE.insert(0, "depot.middleware.Audit")
MIDDLEWARE.extend(["depot.middleware.Trace"])
