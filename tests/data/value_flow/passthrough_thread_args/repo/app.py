import threading

def charge():
    return 1

def refund():
    return 2

class Job:
    def __init__(self, cb):
        self.cb = cb

def run(job):
    job.cb
    return None

def main():
    job = Job(refund)
    t = threading.Thread(target=run, args=(job,))
    t.start()
    t.join()
    return job.cb()  # CALL

main()
