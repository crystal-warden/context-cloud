INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.sessions",
    "boutique",
]

MIDDLEWARE = [
    "boutique.early.Early",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "boutique.middleware.Timing",
    "boutique.middleware.Legacy",
    "boutique.middleware.counting_factory",
    "boutique.middleware.Wrapped",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "OPTIONS": {
            "context_processors": [
                "boutique.context.cart",
                "boutique.context.audited",
                "boutique.context.swapped",
            ],
        },
    },
]
