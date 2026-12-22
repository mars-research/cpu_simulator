# Data-dependent branch, taken with probability p (set by the array contents).
#   rdi = byte array (0/1), rcx = i, rsi = n;  r8 = taken count, r9 = untaken sum
# The work on each side is identical and independent of the branch, so
# cycles(p) - cycles(p=0) is the misprediction cost alone.
    movzx eax, byte ptr [rdi + rcx]
    test eax, eax
    jnz 2f
    add r9, rcx
    jmp 3f
2:
    inc r8
3:
    inc rcx
    cmp rcx, rsi
    jne 1b
