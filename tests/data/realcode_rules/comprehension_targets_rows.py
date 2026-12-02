def firsts(rows):
    return [
        row[0]
        for row in rows
    ]


def keyed(table):
    return {
        key: value
        for (key, value) in table
    }


def flat(grid):
    return [
        cell
        for line in grid
        for cell in line
    ]


def nested(grid):
    return [
        [
            item
            for item in line
        ]
        for line in grid
    ]


def first_none(items):
    return next(
        (_ for _ in items),
        None,
    )


def thrower(error):
    return lambda *args, **kwargs: (_ for _ in ()).throw(error)


def positives(values):
    return [
        found
        for value in values
        if (found := value)
    ]


def starred(rows):
    return [
        rest
        for head, *rest in rows
    ]
