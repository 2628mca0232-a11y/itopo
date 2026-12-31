class Solution:
    def rotation(self, n: int) -> list[int]:
        # Initialize the result list with numbers from 1 to n
        result = list(range(1, n + 1))
        
        # Perform the reverse of the given process to find the initial arrangement
        for k in range(n, 0, -1):
            # Calculate the position where card k should be moved to
            pos = (k * (k + 1) // 2) % n
            # Move the card k to the front
            card_k = result.pop(pos)
            result.insert(0, card_k)
        
        return result
