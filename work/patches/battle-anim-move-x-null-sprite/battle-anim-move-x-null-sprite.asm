; battle-anim-move-x-null-sprite - Battle: Petal Blizzard no longer freezes when a foe fainted earlier in the
; same turn. D-2387 (hack gameplay bug, merged disabled). Why and what: fix.toml next to this file;
; overview work/patches/FIXES.md; work/notes/battle-anim-move-x-null-sprite_fix.md.
;
; Animation script command MoveBattlerX (overlay 8; BattleAnimScriptFunc_MoveBattlerX in pret/pokeplatinum)
; slides one battler's sprite sideways. Its setup (0x021ED978) picks the battler from the script argument
; (attacker, attacker's partner, defender, defender's partner), stores that battler's sprite at +0x18 and
; starts the task 0x021ED8F1, which writes the sprite's X every frame (0x020087B4, strh r2, [r0, #0x26]).
; A battler that fainted earlier in the turn has no sprite any more: the stored pointer is NULL. The twin
; command MoveBattlerX2 checks for that and ends; MoveBattlerX does not. Origin's Petal Blizzard animation
; uses MoveBattlerX on its targets, so in a double battle where Thunderbolt knocks out one foe and the other
; protects, Petal Blizzard's first frames write through NULL. melonDS 1.1 and DSperate raise a data abort
; there and the game freezes as the petals start; DeSmuME does not emulate the protection unit and goes on.
;
; The fix: the setup checks the sprite and, when it is NULL, frees the context and returns through the
; existing 'no battler' exit (0x021EDA22) without starting the task, as MoveBattlerX2 does in effect. To make
; room in place, the offset's sign flip 'mov r0, #0xC; ldrsh r1, [r4, r0]; sub r0, #0xD; mul r0, r1; strh'
; becomes 'ldrh r1, [r4, #0xC]; neg r1, r1; strh' (the same low 16 bits). Every other step, its order, the
; task, its arguments and the literal pool are unchanged.

.nds
.thumb
.include "../include/guards.inc"

.definelabel MoveX_NoBattler,       0x021EDA22   ; add r0, r4, #0; bl Heap_Free; pop {r4-r6, pc}
.definelabel MoveX_SpriteStore,     0x021EDA3C   ; after r0 = GetBattlerSprite(system, battler)  <- edit
.definelabel GetMonSpritePos,       0x021FAEF8
.definelabel GetTransformDirectionX, 0x021EAF5C
.definelabel StartAnimTask,         0x021E5390
.definelabel MoveX_Task,            0x021ED8F1   ; the task that writes the sprite's X (Thumb)

.open "overlay8.bin", 0x021E4DA0

; The exit the new check branches to: read-only guard.
.org MoveX_NoBattler
    expect16_at 0x00, 0x1C20        ; add   r0, r4, #0
    expect16_at 0x02, 0xF62D        ; bl    Heap_Free (1/2)
    expect16_at 0x04, 0xFC8A        ;                 (2/2)
    expect16_at 0x06, 0xBD70        ; pop   {r4-r6, pc}

; Edit: from the sprite store through the literal pool (0x30 bytes), re-laid with the NULL exit.
.org MoveX_SpriteStore
    expect32_at 0x00, 0x31141C21    ; add r1, r4, #0; add r1, #0x14
    expect32_at 0x04, 0xF00D61A0    ; str r0, [r4, #0x18]; bl GetMonSpritePos (1/2)
    expect32_at 0x08, 0x1C28FA59    ; (2/2); add r0, r5, #0
    expect32_at 0x0C, 0xF7FD1C31    ; add r1, r6, #0; bl GetTransformDirectionX (1/2)
    expect32_at 0x10, 0x2800FA87    ; (2/2); cmp r0, #0
    expect32_at 0x14, 0x200CDC04    ; bgt +4; mov r0, #0xC
    expect32_at 0x18, 0x380D5E21    ; ldrsh r1, [r4, r0]; sub r0, #0xD
    expect32_at 0x1C, 0x81A04348    ; mul r0, r1; strh r0, [r4, #0xC]
    expect32_at 0x20, 0x49026E60    ; ldr r0, [r4, #0x64]; ldr r1, =MoveX_Task
    expect32_at 0x24, 0xF7F71C22    ; add r2, r4, #0; bl StartAnimTask (1/2)
    expect32_at 0x28, 0xBD70FC95    ; (2/2); pop {r4-r6, pc}
    expect32_at 0x2C, MoveX_Task
.area 0x30
    str     r0, [r4, #0x18]         ; the battler's sprite
    cmp     r0, #0
    beq     MoveX_NoBattler         ; fainted this turn: no sprite, no task
    add     r1, r4, #0
    add     r1, #0x14
    bl      GetMonSpritePos
    add     r0, r5, #0
    add     r1, r6, #0
    bl      GetTransformDirectionX
    cmp     r0, #0
    bgt     @@start
    ldrh    r1, [r4, #0xC]
    neg     r1, r1
    strh    r1, [r4, #0xC]          ; offset = -offset
@@start:
    ldr     r0, [r4, #0x64]
    ldr     r1, [@@task]
    add     r2, r4, #0
    bl      StartAnimTask
    pop     {r4-r6, pc}
.align 4
@@task:
    .word   MoveX_Task
.endarea

.close
