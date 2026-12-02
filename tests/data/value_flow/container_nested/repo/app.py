def charge():
    return 1

def refund():
    return 2

def audit():
    return 3

GROUPS = [[charge], [refund, audit]]

def main():
    for group in GROUPS:
        for fn in group:
            fn()  # CALL

main()
