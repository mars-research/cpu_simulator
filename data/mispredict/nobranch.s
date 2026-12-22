# Control: same loads and counts, with the branch replaced by data flow (cmov-free adds).
#   rdi = byte array (0/1), rcx = i, rsi = n;  r8 = taken count, r9 = untaken sum
    movzx eax, byte ptr [rdi + rcx]
    add r8, rax
    lea rdx, [rax - 1]
    and rdx, rcx
    add r9, rdx
    inc rcx
    cmp rcx, rsi
    jne 1b
