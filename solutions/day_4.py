# VERIFIED_SOLUTION
class Solution:
    def bitonicArray(self, n: int, l: int, r: int) -> list[int]:
        if n < 3 or l > r or n > 2 * (r - l) + 1:
            return [-1]

        increasing_count = max(1, n - (r - l + 1))
        result = list(range(r - increasing_count, r))
        result.append(r)
        result.extend(r - offset for offset in range(1, n - increasing_count))
        return result
