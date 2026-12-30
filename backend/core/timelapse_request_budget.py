"""Private request-wide verification allowance; never supplied by JSON."""
import time
from modules.archives.timelapse_retirement import _refuse


class VerificationBudget:
    def __init__(self, *, media_wait_seconds=0):
        self.media_wait_seconds = media_wait_seconds
        self.deadline = time.monotonic() + 60
        self.remaining = 32 * (1 << 30)
        self.batch_time_spent = False
        self.progress_committed = False

    def time_spent(self):
        # A batch can stop for the commit reserve before the hard deadline.
        return self.batch_time_spent or time.monotonic() >= self.deadline

    def check(self):
        if time.monotonic()>=self.deadline:_refuse('manifest_limit')

    def consume(self,count):
        self.check()
        if type(count) is not int or count<0 or count>self.remaining:_refuse('manifest_limit')
        self.remaining-=count
