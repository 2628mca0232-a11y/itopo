class Solution:
    def bitonicArray(self, n: int, l: int, r: int) -> list[int]:
        # Check if the sequence length is valid
        if n > 2 * (n // 2) + 1 or l > r:
            return [-1]
        
        # Initialize the result list
        result = []
        
        # Calculate the peak element
        peak = r
        
        # Construct the increasing part of the sequence
        for i in range(1, (n // 2) + 1):
            result.append(peak - i + 1)
        
        # Add the peak element
        result.append(peak)
        
        # Construct the decreasing part of the sequence
        for i in range(1, (n // 2) + 1):
            result.append(peak - i)
        
        return result
