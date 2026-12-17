SECRET_KEY = "x"
USE_TZ = True
INSTALLED_APPS = ["django.contrib.contenttypes", "django.contrib.auth", "typed", "installs", "reverse", "metas", "urlmetas"]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
ABSOLUTE_URL_OVERRIDES = {"installs.talk": lambda talk: "/override/%s" % talk.pk}
