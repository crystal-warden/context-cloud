from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

INSTALLED_APPS = [
    "django.contrib.sessions",
    "depot",
]

MIDDLEWARE = [
    "depot.middleware.Stamp",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "pages"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "depot.context.site",
            ],
        },
    },
]

ROOT_URLCONF = "depot.urls"
