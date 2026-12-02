import logging
import os
import queue


def close_it(handler: logging.Handler):
    handler.close()


def drain(jobs: queue.Queue):
    jobs.put(1)
    return jobs.qsize()


def run():
    plain = logging.Handler()
    plain.close()
    logging.Handler().close()
    to_file = logging.FileHandler(os.devnull)
    to_file.close()
    close_it(logging.FileHandler(os.devnull))
    close_it(plain)
    return drain(queue.PriorityQueue()), drain(queue.Queue())
