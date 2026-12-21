; Reads the MRC88's program flash back over the programming port. Writes no flash.
;
; The v2.27 firmware loads this at $7000 through '*' and jumps to it, as it does Xantech's
; updater (docs/mrc88-firmware-protocol.md). It relies on the state the firmware leaves:
; interrupts masked, registers at $6000, SCI at 9600 baud and routed to the programming port.
; The only thing it writes outside its own RAM and the SCI is the bank latch.
;
; Protocol, after the same handshake as the updater's:
;   'R' bank addr_hi addr_lo count_hi count_lo   each byte echoed, then count bytes of flash
;   $FF                                          echoed, then the firmware restarts
; Bit 15 of the address is forced on, and a read stops at $FFFF, so nothing but program
; flash can be read. After about 30 s without a byte the firmware restarts.
;
; Rebuild the bytes in mrc88/flashreader.py after a change:
;   m68hc11-as -m68hc11 -o r.o flash_reader.s
;   echo "SECTIONS { .text 0x7000 : { *(.text) } }" > r.ld && m68hc11-ld -T r.ld -o r.elf r.o
;   m68hc11-objcopy -O binary -j .text r.elf r.bin && xxd -p r.bin

LATCH    = 0x0000           ; program bank in bits 0-2 (updater $7480)
SHADOW   = 0x6471           ; the firmware's copy of the latch (2:$B964)
REGS     = 0x6000           ; HC11 register block; offsets below
PORTE    = 0x0a             ; bit 5 is clear while the host asserts DTR
SCSR     = 0x2e             ; TDRE $80, TC $40, RDRF $20
SCDR     = 0x2f
IDLE_MAX = 64               ; getc timeouts of about 0.46 s each

        .text
start:  sei
        lds     #0x63ff     ; the firmware's own stack top; this never returns
        ldx     #REGS
        ldaa    #IDLE_MAX
        staa    idle

resync: ldab    #0xff       ; handshake as at updater $7873: $FF, then 'Z', then $A5
        stab    ping
shake:  brset   PORTE,x #0x20 nodtr
        ldab    ping
        bsr     putc
        bsr     getc
        bcs     tick
        cmpb    #0xff
        beq     gotff
        cmpb    #0xa5
        bne     resync
        ldaa    ping
        cmpa    #0x5a
        bne     resync
        bsr     putc        ; B is still $A5
        bra     ready
gotff:  ldab    #0x5a
        stab    ping
        bra     shake
nodtr:  ldab    #0xff
        stab    ping
        bsr     getc        ; for its delay
tick:   dec     idle
        bne     shake
        bra     reboot

ready:  ldaa    #IDLE_MAX
        staa    idle
cmd:    bsr     getc
        bcs     quiet
        cmpb    #0xff
        beq     quit
        cmpb    #'R'
        bne     cmd
        bsr     putc
        bsr     echo
        bcs     quiet
        andb    #0x07
        stab    bank
        bsr     echo
        bcs     quiet
        orab    #0x80
        stab    addr
        bsr     echo
        bcs     quiet
        stab    addr+1
        bsr     echo
        bcs     quiet
        stab    count
        bsr     echo
        bcs     quiet
        stab    count+1
        ldab    SHADOW
        andb    #0xf8
        orab    bank
        stab    LATCH
        ldy     addr
next:   ldd     count
        beq     ready
        subd    #1
        std     count
        ldab    0,y
        bsr     putc
        iny
        bne     next
        bra     ready       ; never past $FFFF

quiet:  dec     idle
        bne     cmd
        bra     reboot
quit:   bsr     putc
reboot: brclr   SCSR,x #0x40 reboot
        ldab    SHADOW
        andb    #0xf8
        orab    #0x03       ; as the updater does at $705E
        stab    LATCH
        jmp     0x8000

putc:   brclr   SCSR,x #0x80 putc
        stab    SCDR,x
        rts

getc:   ldy     #0          ; carry set on timeout; uses Y
poll:   brset   SCSR,x #0x20 got
        dey
        bne     poll
        sec
        rts
got:    ldab    SCDR,x
        clc
        rts

echo:   bsr     getc
        bcs     done
        bsr     putc        ; leaves carry alone
done:   rts

idle:   .byte   0
ping:   .byte   0
bank:   .byte   0
addr:   .word   0
count:  .word   0
