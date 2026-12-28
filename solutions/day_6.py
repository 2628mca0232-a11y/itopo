class Solution:
    def minSubsets(self, arr: list[int]) -> int:
        # Initialize a set to keep track of elements in the current subset
        current_subset = set()
        
        # Initialize the number of subsets
        subsets = 0
        
        # Iterate through the array
        for num in arr:
            # If the element is not in the current subset, add it
            if num not in current_subset:
                current_subset.add(num)
            else:
                # If the element is already in the current subset, create a new subset
                subsets += 1
                current_subset = {num}
        
        # If there are any elements left in the current subset, it forms another subset
        if current_subset:
            subsets += 1
        
        return subsets
