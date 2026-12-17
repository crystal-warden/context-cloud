INSTALLED_APPS = [
    "django.contrib.sessions",
    "bazaar",
]

MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "bazaar.middleware.Timing",
    "bazaar.middleware.Legacy",
    "bazaar.middleware.counting_factory",
    "bazaar.middleware.Bare",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "bazaar.context.cart",
            ],
        },
    },
    {
        "BACKEND": "django.template.backends.jinja2.Jinja2",
        "OPTIONS": {
            "context_processors": ["bazaar.context.for_jinja"],
        },
    },
]

ROOT_URLCONF = "bazaar.urls"
