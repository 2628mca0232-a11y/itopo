class Solution:
    def subarrayRanges(self, arr: list[int]) -> int:
        n = len(arr)
        total_sum = 0
        
        # Function to calculate the sum of subarray ranges using monotonic stack
        def calculate_sum(is_max):
            stack = []
            left = [-1] * n
            right = [n] * n
            
            for i in range(n):
                while stack and (arr[stack[-1]] < arr[i] if is_max else arr[stack[-1]] > arr[i]):
                    stack.pop()
                if stack:
                    left[i] = stack[-1]
                stack.append(i)
            
            stack = []
            for i in range(n-1, -1, -1):
                while stack and (arr[stack[-1]] < arr[i] if is_max else arr[stack[-1]] > arr[i]):
                    stack.pop()
                if stack:
                    right[i] = stack[-1]
                stack.append(i)
            
            for i in range(n):
                total_sum += arr[i] * (i - left[i]) * (right[i] - i)
        
        # Calculate the sum of subarray ranges for maximum and minimum values
        calculate_sum(True)
        calculate_sum(False)
        
        return total_sum
