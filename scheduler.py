"""Single local scheduler; one probe at a time, no catch-up bursts."""
import logging
import threading


class Scheduler:
    def __init__(self, availability):
        self.availability = availability
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._loop, name='dqr-scheduler')

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopping.set()
        if self.thread.is_alive():
            self.thread.join()

    def tick(self):
        if self.stopping.is_set():
            return False
        host = self.availability.next_due_host()
        if host is None or self.stopping.is_set():
            return False
        # run() rechecks due time and ACTIVE state under the shared probe lock.
        self.availability.run(host, scheduled=True)
        return True

    def _loop(self):
        while not self.stopping.is_set():
            delay = 2
            try:
                self.tick()
            except ValueError:
                # Manual probe, pause or another change won the race. Retry gently.
                delay = 5
            except Exception:
                logging.exception('Falha interna no agendador DQR')
                delay = 15
            self.stopping.wait(delay)
