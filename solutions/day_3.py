# VERIFIED_SOLUTION
class Solution:
    def minDeques(self, arr):
        n = len(arr)
        if n <= 1:
            return n
        pos = [idx for _, idx in sorted((val, idx) for idx, val in enumerate(arr))]
        deques = 1
        direction = -1
        for i in range(1, n):
            if direction == -1:
                if pos[i] > pos[i - 1]:
                    direction = 1
            else:
                if pos[i] < pos[i - 1]:
                    deques += 1
                    direction = -1
        return deques
