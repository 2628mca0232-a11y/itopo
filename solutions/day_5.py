# VERIFIED_SOLUTION


class Solution:
    def subarrayRanges(self, arr: list[int]) -> int:
        def contribution(is_max: bool) -> int:
            total = 0
            stack = []
            n = len(arr)

            for i in range(n + 1):
                while stack and (
                    i == n
                    or (arr[stack[-1]] <= arr[i] if is_max else arr[stack[-1]] >= arr[i])
                ):
                    index = stack.pop()
                    left = stack[-1] if stack else -1
                    total += arr[index] * (index - left) * (i - index)
                if i < n:
                    stack.append(i)
            return total

        return contribution(True) - contribution(False)
