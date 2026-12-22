.intel_syntax noprefix
.text
.globl kernel
kernel:                 # rdi=a rsi=n rdx=out
    push rdx
    xor ecx, ecx
    xor r8d, r8d
    xor r9d, r9d
    .p2align 6
1:
.include KERNEL
    pop rdx
    mov [rdx], r8
    mov [rdx+8], r9
    ret
.section .note.GNU-stack,"",@progbits
