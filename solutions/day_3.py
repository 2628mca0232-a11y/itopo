class Solution:
    def minDeques(self, arr: list[int]) -> int:
        from collections import deque
        
        if not arr:
            return 0
        
        deques = [deque()]
        for num in arr:
            inserted = False
            for i, dq in enumerate(deques):
                if num <= dq[0]:
                    dq.appendleft(num)
                    inserted = True
                    break
                elif num >= dq[-1]:
                    dq.append(num)
                    inserted = True
                    break
                elif num > dq[0] and num < dq[-1]:
                    dq.insert(bisect.bisect(dq, num), num)
                    inserted = True
                    break
            if not inserted:
                deques.append(deque([num]))
        
        return len(deques)
