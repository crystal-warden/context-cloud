from datetime import date, timedelta


def due_date(found_on, severity):
    return found_on + timedelta(days=10 if severity == "major" else 30)
