# VERIFIED_SOLUTION
from bisect import bisect_right


class Solution:
    def minDecreasingSub(self, arr):
        ends = []
        for x in arr:
            idx = bisect_right(ends, x)
            if idx == len(ends):
                ends.append(x)
            else:
                ends[idx] = x
        return len(ends)
