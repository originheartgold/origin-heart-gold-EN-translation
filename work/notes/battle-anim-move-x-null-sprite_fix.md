# Petal Blizzard freeze after a foe faints earlier in the turn (2026-12-20)

A player's report: in a double battle, Venusaur's Petal Blizzard froze the game. One foe had already been knocked
out in that turn. It reproduces on the rc8 release, and the fix is `work/patches/battle-anim-move-x-null-sprite`
(D-2387, merged disabled).

## Reproduction

- ROM: the rc8 English build (`Pokemon Origin HeartGold v4.0.3 EN 1.0.0-rc8`). Its overlay 8 is untouched by every
  fix, so it should match the Chinese ROM's.
- Save: the player's own, standing below the hidden ninja trainer on Route 12. That trainer's double battle is
  Golbat Lv31 and Skuntank Lv32 against Venusaur and Pikachu Lv38.
- Turn 1: Pikachu uses Thunderbolt on Golbat, and Venusaur uses Petal Blizzard. When the battle seed orders the turn
  as Thunderbolt (Golbat faints), then Skuntank's Protect, then Petal Blizzard, the game freezes as the petals
  start.
- The battle seed is fixed when the battle starts, so waiting at the command menu changes nothing. Varying the delay
  inside the trainer's dialogue gives different seeds. Out of 30 such seeds, 20 froze on melonDS 1.1 with the
  recompiler. In the other 10, the turn went another way: Petal Blizzard moved before Thunderbolt, or Skuntank
  attacked instead of protecting.
- Emulators: melonDS 1.1 freezes with the interpreter (data abort) and with the recompiler (prefetch abort).
  DSperate, a separate DS emulator, freezes too. DeSmuME and real hardware are untested. DeSmuME does not emulate the
  ARM9 protection unit and is expected to go on.

## Cause

melonDS's interpreter at the abort: PC 0x020087B4 (`strh r2, [r0, #0x26]`), r0 = 0, LR 0x021ED963. The caller is
the task of the animation script command MoveBattlerX in overlay 8 (RAM 0x021E4DA0). It is the same code as
`BattleAnimScriptFunc_MoveBattlerX` / `BattleAnimTask_MoveBattlerX` in pret/pokeplatinum
(`src/battle_anim/script_funcs_3.c`):

- The setup (0x021ED978) reads the target from the script (attacker, attacker's partner, defender, defender's
  partner), calls `BattleAnimSystem_GetBattlerSprite` (0x021E89E0) and stores the result at +0x18 without a check.
  It then reads the sprite's position (0x021FAEF8) and starts the task 0x021ED8F1.
- The task writes the sprite's X every frame through `PokemonSprite_SetAttribute` (0x02008740), whose X case is the
  faulting store.
- A battler that fainted earlier in the turn has no sprite any more, so the pointer is NULL. The twin command
  MoveBattlerX2 checks for that and ends the task (state 0xFF); MoveBattlerX does not.

Origin's Petal Blizzard animation uses MoveBattlerX on its targets, so it is the first move found to reach this
code with a fainted target.

## Fix

The setup checks the sprite right after storing it. When it is NULL, the setup branches to its existing "no
battler" exit (0x021EDA22: free the context, return) and never starts the task. To fit in place, the offset's sign
flip (`mov r0, #0xC; ldrsh r1, [r4, r0]; sub r0, #0xD; mul r0, r1; strh`) becomes `ldrh; neg; strh`, which writes
the same low 16 bits. The block from 0x021EDA3C through its literal pool keeps its 0x30 bytes, its literal and every
call.

## Checks (headless, the rc8 build with this fix written into overlay 8)

| Battle | Emulator | Runs | Aborts | Notes |
|---|---|---|---|---|
| Double, 30 seeds | melonDS 1.1, recompiler | 30 | 0 | the 20 seeds that froze without the fix play out |
| Double, 10 seeds | melonDS 1.1, interpreter | 10 | 0 | |
| Double, 16 seeds | DSperate | 16 | 0 | |
| Single, fished on Route 12 | melonDS 1.1, interpreter | 8 | 0 | "Venusaur used PetalBlizzrd!" shown in each |
| Double, the same 30 seeds, no fix | melonDS 1.1, recompiler | 30 | 20 | control |

In every fixed run the turn ends and the next command menu or the end of the battle follows.
