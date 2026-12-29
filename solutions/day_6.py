class Solution:
    def minSubsets(self, arr: list[int]) -> int:
        # Use a set to find the number of unique elements
        unique_elements = set(arr)
        # The number of unique elements is the minimum number of subsets needed
        return len(unique_elements)
