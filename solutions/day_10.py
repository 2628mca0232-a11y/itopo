# VERIFIED_SOLUTION
class Solution:
    def countSubarrays(self, arr, l, r):
        def count_at_most(bound):
            total = 0
            length = 0
            for x in arr:
                if x <= bound:
                    length += 1
                    total += length
                else:
                    length = 0
            return total

        return count_at_most(r) - count_at_most(l - 1) 
