# VERIFIED_SOLUTION
class Solution:
    def rotation(self, n):
        res = [0] * n
        bit = [i & -i for i in range(n + 1)]
        max_pow = 1 << (n.bit_length() - 1)

        cur = 0
        for k in range(1, n + 1):
            rem = n - k + 1
            cur = (cur + k) % rem
            target = cur + 1

            pos = 0
            step = max_pow
            while step > 0:
                nxt = pos + step
                if nxt <= n and bit[nxt] < target:
                    target -= bit[nxt]
                    pos = nxt
                step >>= 1
            pos += 1

            res[pos - 1] = k

            j = pos
            while j <= n:
                bit[j] -= 1
                j += j & -j

        return res
