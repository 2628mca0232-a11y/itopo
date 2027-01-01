class Solution:
    def minDecreasingSub(self, arr):
        if not arr:
            return 0
        
        counter = 0
        current_subsequence = []
        
        for i in range(len(arr)):
            if not current_subsequence or arr[i] < current_subsequence[-1]:
                current_subsequence.append(arr[i])
            else:
                counter += 1
                current_subsequence = [arr[i]]
        
        return counter + 1
