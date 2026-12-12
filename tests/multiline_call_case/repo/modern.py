import lib


def through_param(builder: lib.Builder, kind):
    match kind:
        case "built":
            return (builder
                    .start()
                    .build())
    return None
