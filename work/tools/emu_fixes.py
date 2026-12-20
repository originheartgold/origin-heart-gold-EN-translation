"""emu_fixes - one emulator scenario per fix in work/patches: the fix's effect, seen in game.

Each scenario plays one screen or path on a ROM and records what the game did there (hooked arguments of the
patched instructions, return values, RAM tables the screen uses, pixel measurements). Per fix a classifier turns
those observations into 'fixed' (the fix's behaviour), 'original' (the Chinese hack's behaviour) or 'unclear'.
The proof for a fix is a pair of runs:

    the fixed ROM (a normal build)                       -> every fix it covers is 'fixed'
    the control ROM (build.py --without <fix>, plus the fixes that require it)   -> that fix is 'original'

A scenario that shows the fix on the fixed ROM but cannot tell it apart on the control proves nothing, so the
control run is part of every check. Graphics scenarios compare a screen crop with the same crop on the
untouched Chinese ROM (the 'reference' run): 'original' when it is identical, 'fixed' when it is the approved
one (emu_fixes_crops.json), 'pending' when it differs but the user has not approved it yet (the run passes and
the report lists it; record an approval with `emu_harness.py fixes-approve --from RUN --crops C,... --by WHO`).

    <venv>/bin/python work/tools/emu_harness.py fixes --rom FIXED.nds --controls DIR [--build-controls]
        [--case all|<scenario or fix id>,...] [--out DIR] [--sav-dir DIR] [--jobs 3] [--approval-dir DIR]

--controls DIR holds the control ROMs as no-<fix>.nds; --build-controls builds the missing ones there,
--rebuild-controls all selected ones (build.py --no-patch --without <fix>[,<fixes that require it>]; about 7 s
each). A control must come from the same tree as the fixed ROM: check.py --full --emu rebuilds them. The report
(<out>/fixes_report.json) has one row per fix: scenario, the state on the fixed ROM and on its control, the
evidence and the time. Exit 0 only when every selected fix is 'fixed' on the fixed ROM and 'original' on its
control. COVERAGE lists every fix in work/patches: its scenario, or why it has none (test_emu_fixes.py keeps
the list complete and each fix.toml's evidence pointing at its scenario).

Nothing is written next to the ROMs or saves: every run imports its save into a private emulator folder.
Screenshots, crops and reports go to --out (work/build, git-ignored). Addresses are the hack's (IPKJ base) and
are the same in our build; each is cited from the fix's .listing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
WORK = TOOLS.parent
CHARMAP = TOOLS / "charmap_en.tsv"

# --------------------------------------------------------------------------------------------- coverage
# fix id -> scenario names that cover it (every scenario run on the fixed ROM and on no-<fix>.nds)
COVERAGE = {
    "namelen": ("naming", "newgame"),
    "naming-keyboard": ("naming",),
    "gfx-naming-tabs": ("naming",),
    "outfit-chooser-strings": ("newgame",),
    "gfx-title-subtitle": ("newgame",),
    "pcbox-name-width": ("pcbox",),
    "ivev-panel": ("ivev",),
    "gfx-type-icons": ("ivev", "battle"),
    "antipiracy": ("antipiracy",),
    "font-glyphs": ("font",),
    "text-speed": ("textspeed",),
    "msgload": ("msgload",),
    "overworld-texture-frame-bounds": ("texture-bounds",),
    "bulbasaur-reflection-boundary": ("reflection",),
    "pryce-weather-rule": ("pryce",),
    "battle-message-variant": ("battle-variant",),
    "faint-waits-for-hp-bar": ("multihit-ko",),
    "battle-party-status-sync": ("healbell",),
    "cute-charm-infatuation": ("cutecharm",),
    "battle-heal-hpbar-switched-out": ("battle-heal",),
    "gfx-bag-labels": ("bag",),
    "gfx-linkcapture-bar": ("bag",),
    "gfx-dex-header": ("dex",),
    "gfx-dex-type-badges": ("dex",),
    "gfx-trainer-card": ("card",),
    "gfx-pokegear-calendar": ("pokegear",),
    "gfx-yes-no-buttons": ("save",),
    "gfx-summary-labels": ("summary-status",),
    "gfx-battle-status-icons": ("battle-status",),
    "gfx-weather-banners": ("battle-status",),
    "gfx-battle-panel-labels": ("battle-status",),
    "gfx-pokeathlon": ("pokeathlon",),
    "battle-message-error-marker": ("battle-error-marker",),
    "battle-message-references": ("battle-references",),
    "evolution-moves": ("evolution",),
    "safari-no-wild-double": ("safari",),
    "type-change-message": ("typechange",),
    "trade-evolutions-levelup": ("trade-evo",),
    "evolution-items-use": ("stone-use",),
    "petilil-hisuian-lilligant": ("petilil-evo",),
    "battle-faint-cry": ("faintcry",),
    "battle-hit-sound": ("hitsound",),
}
# fix id -> why no scenario of this command covers it (honest gaps; see work/notes/emu_harness.md)
UNCOVERED = {
    "ability-banner": "Dedicated emu_ability_banner.py verifies native single-battle banners on both sides; "
                      "run separately. Doubles placement remains unverified; see work/notes/ability_banner_fix.md.",
    "overworld-pokemon-sprites": "No scenario in this unified runner; emu_overworld_sprites.py (run separately, cases pewter, "
                                 "lighthouse, pewter-talk) shows the Pewter Jigglypuff and the Lighthouse Ampharos and the Pewter "
                                 "text/cry on the Chinese ROM, a build without the fix and the fixed build; "
                                 "test_overworld_pokemon_sprites.py pins every changed sprite id; see "
                                 "work/notes/overworld-pokemon-sprite-mismatch_fix.md.",
    "overworld-pokemon-cries": "No scenario in this unified runner; emu_overworld_sprites.py --case cianwood-talk (run separately) "
                               "records the PlayCry species of a Pokemon Center Unown (180 on the Chinese ROM, 201 fixed); "
                               "test_overworld_pokemon_cries.py checks the cry of all 29 objects against their drawn species; see "
                               "work/notes/overworld-pokemon-sprite-mismatch_fix.md.",
    "safari-zone-closed": "No scenario in this unified runner; emu_safari_closed.py separately walks to the gate "
                          "counters and the two door tiles on a build with and without the fix, and "
                          "test_safari_zone_closed.py checks the script and warp bytes without the emulator.",
    "reward-qty": "No scenario in this unified runner; emu_reward_qty.py separately runs the Viridian Academy reward and "
                  "other CallStd 2033/2008 gifts on a build with and without the fix, and test_reward_qty.py checks the "
                  "script traces without the emulator.",
    "victory-road-arch-movement-wait": "No scenario in this unified runner: DeSmuME does not emulate the ARM9 "
                                       "protection unit and never freezes there. The layer's freeze part runs "
                                       "emu_hang.py --case victory_road_arch on melonDS (build passes, untouched "
                                       "Chinese ROM hangs at 0x0204FAD8); see D-2415.",
    "battle-anim-move-x-null-sprite": "No scenario in this unified runner: DeSmuME does not emulate the ARM9 "
                                      "protection unit, so the NULL write in MoveBattlerX never freezes it. "
                                      "Reproduced and checked on melonDS 1.1 and DSperate (see fix.toml).",
    "honey-gather": "Dedicated emu_honey_gather.py checks native rewards and Bag insertion; run separately.",
    "startup-content-warning": "Dedicated emu_startup_warning.py captures the native startup screens; run separately.",
    "zero-pp-struggle": "No scenario in this unified runner; emu_struggle.py separately verifies paired "
                        "built-ROM exhausted-move cases, native damage/recoil, next turns and positive "
                        "controls. test_zero_pp_struggle.py executes the assembled guard. Natural story "
                        "cleanup, Bag/switch/run UI sequences and all doubles configurations are untested; "
                        "see work/notes/issue03_struggle_fix_20261009.md.",
    "rock-tunnel-corner-loss": "No scenario in this unified runner; emu_rock_tunnel.py separately verifies "
                               "paired built-ROM loss/whiteout and retry using a controlled scene fixture. "
                               "Structural outcome tests pass; complete victory runtime evidence remains "
                               "limited. See work/notes/issue05_rock_tunnel_fix_20261009.md.",
    "magcargo-loss-whiteout": "No scenario in this unified runner; the private issue06/fix/runtime.py runner "
                              "verifies native built-ROM loss, whiteout, healing, movement and preserved "
                              "one-visit state with a controlled post-grunts fixture. Knockout/capture/flee/"
                              "draw are structurally verified, without separate outcome runtime runs; see "
                              "work/notes/issue06_magcargo_fix_20261009.md.",
    "expedition-completed-progress": "No scenario in this unified runner; native_script_state.py executes "
                                    "actual native handlers in the paired built-ROM shared-progress matrix "
                                    "(104 cases per build). Complete scenes, map reload and native save/reload "
                                    "remain untested; see work/notes/issue10_shared_progress_fix_20261009.md.",
    "hooh-panel-silver-marker": "No scenario in this unified runner; native_script_state.py executes actual "
                                "native handlers in the paired built-ROM shared-progress matrix (104 cases "
                                "per build), verifying ClearFlag0 preserves Silver's marker. Complete scenes, "
                                "map reload and native save/reload remain untested; see "
                                "work/notes/issue10_shared_progress_fix_20261009.md.",
    "sibling-ribbon-freeze": "No scenario in this unified runner; the one-off guide0813 'ribbon' recipe (removed from "
                             "develop, 2e6fe55^) was rerun on 2026-10-12 against the Chinese ROM and the same ROM "
                             "with this fix: all seven siblings end at End with no invalid opcode. test_sibling_"
                             "ribbon_freeze.py pins the bytes and decodes the scripts; see "
                             "work/notes/sibling_ribbon_freeze_fix.md.",
    "ss-anne-softlock": "No scenario in this unified runner; the one-off vqueue 'ssanne_story' recipe (removed from "
                        "develop, 2e6fe55^) was rerun on 2026-10-12 from a scratch copy of the tools: real boarding, "
                        "arrival scene, Captain's speech, talk-to-NPC orders (old boy / Honey / Blue / Captain) on the "
                        "Chinese ROM, rc7, a built control and the built fix. See "
                        "work/notes/ss-anne-softlock_fix.md.",
    "blank-player-name": "No scenario in this unified runner (disabled fix). test_blank_player_name.py pins the "
                         "bytes and decodes the scripts; the Dragon's Den, Pallet and Route 2 lines were "
                         "reproduced in an emulator on the Chinese ROM and the patched ROM (see "
                         "work/notes/blank-player-name_fix.md).",
    "blank-player-name-batch": "No scenario in this unified runner (disabled fix). test_script_insert.py checks the "
                               "insert mechanism on synthetic scripts and, on every one of the 36 patched members, "
                               "that the decode is the original plus the inserted commands with every relative "
                               "operand on the same target; sampled scenes were run in an emulator on the Chinese "
                               "ROM and the patched ROM (see work/notes/blank-player-name-batch_fix.md).",
    "blank-player-name-class-c": "No scenario in this unified runner (disabled fix). test_blank_player_name_class_c.py "
                                 "checks the five inserts on the Chinese ROM's members; every site was run in an "
                                 "emulator on the Chinese ROM, the patched ROM, rc7 and rc7 plus the fix (see "
                                 "work/notes/blank-player-name-class-c_fix.md).",
    "photographer-no-healthy-mon": "No scenario in this unified runner (disabled fix). test_photographer_no_healthy_mon.py pins the insert on the Chinese ROM's member 733; the scene was run in melonDS and DeSmuME (see work/notes/photographer-no-healthy-mon_fix.md).",
    "giovanni-hotspring-loss": "No scenario in this unified runner (disabled fix). test_giovanni_hotspring_loss.py pins the insert on member 844; the loss was run in DeSmuME on rc7 plus the fix (see work/notes/giovanni-hotspring-loss_fix.md).",
    "forest-of-time-sammy-guard": "No scenario in this unified runner (disabled fix). test_forest_of_time_sammy_guard.py pins the two inserts on member 52; the Forest of Time scenes were run in DeSmuME on the Chinese ROM, rc7 and rc7 plus the fix with the hunt state forced (see work/notes/forest-of-time-sammy-guard_fix.md).",
    "route3-misty-actors": "No scenario in this unified runner (disabled fix). test_route3_misty_actors.py pins the insert on member 175; the scene was run in DeSmuME with the state forced (see work/notes/route3-misty-actors_fix.md).",
    "tutor-blackthorn-play-rough": "No scenario in this unified runner (disabled fix). test_tutor_blackthorn_play_rough.py pins the four byte edits on member 944 (see work/notes/tutor-blackthorn-play-rough_fix.md).",
    "tutor-saffron-volt-switch": "No scenario in this unified runner (disabled fix). test_tutor_saffron_volt_switch.py pins the three byte edits on member 829 (see work/notes/tutor-saffron-volt-switch_fix.md).",
    "double-battle-single-fallback": "No scenario in this unified runner (disabled fix). test_double_battle_single_fallback.py pins the hook bytes; DeSmuME and melonDS runs are in work/notes/double-battle-single-fallback_fix.md.",
    "fortune-ideal-price-check": "No scenario in this unified runner (disabled fix). test_fortune_ideal_price_check.py pins the operand edit on member 895; the script was run in DeSmuME on the Chinese ROM, rc7 and rc7 plus the fix (see work/notes/fortune_ideal_price_check_investigation.md).",
    "ssanne-tm-price-check": "No scenario in this unified runner (disabled fix). test_ssanne_tm_price_check.py pins the operand edit on member 156; the script was run in DeSmuME on the Chinese ROM, rc7 and rc7 plus the fix (see work/notes/ssanne_tm_price_check_investigation.md).",
    "gamecorner-500-coins": "No scenario in this unified runner (disabled fix). test_gamecorner_500_coins.py pins the operand edit on member 903; the script was run in DeSmuME on the Chinese ROM, rc7 and rc7 plus the fix (see work/notes/gamecorner_500_coins_investigation.md).",
    "haircut-younger-price-check": "No scenario in this unified runner (disabled fix). test_haircut_younger_price_check.py pins the operand edit on member 94; the script was run in DeSmuME on the Chinese ROM, rc7 and rc7 plus the fix (see work/notes/haircut_younger_price_check_investigation.md).",
    "romance-mail-mismatch": "No scenario in this unified runner (disabled fix). test_romance_mail_mismatch.py "
                             "pins the three byte edits against the Chinese ROM's scripts; see "
                             "work/notes/romance_mail_mismatch_fix.md.",
    "trainer-abilities": "No scenario in this unified runner. test_trainer_abilities.py pins the 54 patched "
                         "halfwords and the reported slots against the Chinese ROM; emu_trainer_abilities.py hooks "
                         "the party loader and prints the ability the game gives each Pokemon (CN, build without "
                         "and build with the fix); see work/notes/trainer-abilities_fix.md.",
    "mortar-invalid-flag-noop": "No scenario in this unified runner; native_script_state.py executes actual "
                                "native flag handlers in 20 bounded cases per paired build, checking SetFlag0 "
                                "and preserved progress/Pokedex bytes. Complete scenes, map reload and native "
                                "save/reload remain untested; see work/notes/issue09_story_flags_fix_20261009.md.",
    "double-battle-targeting": "No targeting scenario in this unified runner yet; the dedicated "
                               "emu_double_target.py runner freshly passed 26/26 CN/EN cases, including "
                               "mirrored ally selection, A acceptance/engine submission, next-turn "
                               "progression and a historical Option 2 negative control. See "
                               "work/notes/double_target_horizontal_validation.md. Exhaustive assembled "
                               "host coverage remains in test_double_target.py.",
    "lugia-animation-state-bounds": "emu_lugia.py separately checks the supplied Whirl Islands save; "
                                    "the private save is not a standard fixtures-directory input",
    "gfx-battle-result-labels": "graphics; a/1/0/4 #5 (WIN / LOSE / DRAW) is shown only by the result display of link "
                                "and facility battles: a wild or scripted trainer battle never opens a/1/0/4 (read "
                                "watch on its path, 2026-10-09), and the harness has no link partner and no Battle "
                                "Frontier recipe",
    "gfx-jp-buttons": "graphics; a/1/1/3 #30 (CANCEL) is loaded only by three init routines of overlay 71 (main menu, "
                      "ov71+0x6D90, +0x8534, +0xACD8) that none of the reachable main-menu flows ran (Continue, "
                      "Mystery Gift: friend / wireless / WFC, Pokewalker without a boxed Pokemon, WFC settings; hooks, "
                      "2026-10-09): they need a wireless partner; the START button (a/2/1/5 #16) is not the "
                      "Pokeathlon's START (that one is the same on the Chinese ROM) and its screen was not found",
}

# --------------------------------------------------------------------------------------------- addresses
# namelen (namelen.listing): the maxLen argument r3 of NamingScreen_CreateArgs (0x02081DA4) and of
# CallTask_NamingScreen (0x0203EDEC); a call is attributed to its site by the return address (bl + 4).
CREATE_ARGS = 0x02081DA4
CALL_TASK_NAMING = 0x0203EDEC
NAMING_SITES = {   # address of the bl -> (fix.toml region id, fixed maxLen, original maxLen)
    0x02042864: ("namelen-player-script", 7, 5),
    0x02042894: ("namelen-rival-script", 7, 5),
    0x02042920: ("namelen-nickname-script", 10, 5),
    0x020490DC: ("namelen-group-script", 7, 5),
    0x02090946: ("namelen-nickname-egg", 10, 5),
    0x02228DAE: ("namelen-kind7", 7, 5),
    0x021E49D2: ("namelen-player-intro", 7, 5),
    0x021E49EA: ("namelen-rival-intro", 7, 5),
}
# naming-keyboard (naming-keyboard.listing): the key handler's page-0 branch at 0x02083C24 ('bne insert' in
# the hack, 'b insert' fixed); the instruction after it is the first of the pinyin IME path.
NAMING_IME_PATH = 0x02083C26
CH_A = 0x012B                       # 'A' (charmap_en.tsv; the first key of the ABC page and the cursor's start)
# outfit-chooser-strings (overlay58 at 0x021E83C0, outfit-chooser-strings.listing)
OV58 = 0x021E83C0
OV58_ITEM_PTRS = OV58 + 0x7C0       # u32[3]: list items 1, 2, 3
OV58_OK_LITERAL = OV58 + 0x4E4      # u32: the 'OK' item
OV58_ORIGINAL_SLOTS = (OV58 + 0x6F0, OV58 + 0x710)   # where the hack's four strings live
OV58_STRINGS = (OV58 + 0x6F0, OV58 + 0x818)   # the hack's strings and the relocated English ones (watched reads)
# pcbox-name-width (pcbox-name-width.listing): the PC box top-screen WindowTemplate table in overlay 16
PCBOX_TEMPLATES = 0x021F781C        # [0] = species name window {bg 4, x 8, y 5, width, height 2, pal 15, 0x69}
PC_STD_SCRIPT = 2010                # the Pokemon Center PC (found by running std scripts 2000-2039)
PC_MAP = (69, 4, 9)                 # Cherrygrove Pokemon Center 1F, in front of the PC
NAME_BOX = (120, 40, 128, 56)       # screenshot box: the 8th tile of the name window (x 120-127, top screen)
NAME_ROW = (64, 40, 128, 56)        # the whole name window (8 tiles from x 64; the gender icon starts at x 128)
PCBOX_BASES = {"fixed": [0x69, 0x79, 0x89, 0x0F, 0x95, 0x99, 0xA5, 0xB5, 0xCB],     # templates [0]-[8], base tile
               "original": [0x69, 0x77, 0x87, 0x0F, 0x93, 0x97, 0xA3, 0xB3, 0xC9]}  # (pcbox-name-width.asm)
# ivev-panel (ivev-panel.listing): 'movs r2, #x' before bl 0x0208C154 (IV numbers), 'movs r3, #x' before the
# 'IVs' header print; the EV column is drawn with x 0x40 by the same routine and is not changed.
IVEV_IV_CALL = 0x0208C264
IVEV_HEADER_CALL = 0x0208C1E4
IVEV_EV_X = 0x40
IVEV_ROWS = [(56, 72), (72, 88), (88, 104), (104, 120), (120, 136), (136, 152)]   # HP .. Speed (screenshot y)
IVEV_X = (150, 256)
# evolution-moves (evolution-moves.listing): the evolution scene's learn call (0x02074BD4, bl TryLearnOnEvolution
# fixed, bl 0x02070870 in the hack) returns at 0x02074BD8: r0 = the move learned, 0xFFFE (already known), 0xFFFF
# (four moves: the forget-a-move flow follows) or 0 (nothing left); the move it looked at is the u16 at sp + 0xE.
# Level-up without evolution: the Rare Candy's learn call at 0x020806F2 returns at 0x020806F6.
EVO_LEARN_RETURN = 0x02074BD8
LEVELUP_LEARN_RETURN = 0x020806F6
RARE_CANDY_ITEM, THUNDER_STONE_ITEM = 50, 83
TACKLE, GROWL, EMBER, SCRATCH = 33, 45, 52, 10
# case: (species, level, moves, item (None: Rare Candy), friendship or None, species after, evolution moves
# (level 0 in the learnset: offered only with the fix), moves of the new level (learned with and without it))
EVOLUTION_CASES = {
    "charizard": (5, 35, (TACKLE, 0, 0, 0), None, None, 6, (403,), ()),               # Air Slash
    "charizard_full": (5, 35, (TACKLE, GROWL, EMBER, SCRATCH), None, None, 6, (403,), ()),   # forget Tackle
    "charizard_lv39": (5, 38, (TACKLE, 0, 0, 0), None, None, 6, (403,), (184,)),      # + Scary Face (Lv39)
    "gyarados": (129, 19, (TACKLE, 0, 0, 0), None, None, 130, (44,), ()),             # Bite
    "crobat": (42, 29, (TACKLE, 0, 0, 0), None, 255, 169, (440,), ()),                # Cross Poison
    "raichu_stone": (25, 20, (TACKLE, 0, 0, 0), THUNDER_STONE_ITEM, None, 26, (9,), ()),   # Thunder Punch
    "charizard_levelup": (6, 40, (TACKLE, 0, 0, 0), None, None, 6, (), ()),           # no evolution: no Air Slash
    # Beak Blast (690) is Toucannon's level-0 move and its Lv28 move, the evolution level: offered once in both
    "toucannon": (732, 27, (TACKLE, 0, 0, 0), None, None, 733, (), (690,)),
    "toucannon_decline": (732, 27, (TACKLE, GROWL, EMBER, SCRATCH), None, None, 733, (), ()),   # B: give up, once
    # three level-0 moves (Stockpile 254, Swallow 256, Spit Up 255); Stockpile known already: 0xFFFE, silent
    "lanturn": (170, 26, (TACKLE, 254, 0, 0), None, None, 171, (256, 255), ()),
}
EVOLUTION_LEVELUP_ONLY_FORBIDDEN = 403      # charizard_levelup must not be offered Air Slash on a plain level-up
EVOLUTION_DECLINE = {"toucannon_decline"}   # these cases answer 'Make it forget another move?' with B (give up)
# trade-evolutions-levelup (fix.toml [[narc_bytes]], a/0/3/4): one Rare Candy each. case: (species, level before,
# species after with the fix, species after without it). Roggenrola (Lv 25, unchanged) evolves on both builds:
# it shows the candy and the evolution scene ran, so a Boldore that stays Boldore on the control is the hack's data.
TRADE_EVO_CANDY = 50                # Rare Candy (Medicine pocket)
TACKLE_MOVE = 33
TRADE_EVO_CASES = {
    "boldore": (525, 34, 526, 525),     # Boldore Lv 34 -> 35: Gigalith with the fix, Boldore (trade) without
    "gurdurr": (533, 39, 534, 533),     # Gurdurr Lv 39 -> 40: Conkeldurr with the fix, Gurdurr without
    "roggenrola": (524, 24, 525, 525),  # Roggenrola Lv 24 -> 25: Boldore on both (the hack's own level-up record)
}
# evolution-items-use (fix.toml [[narc_bytes]], a/0/1/7): the Items-pocket item is used on a party Pokemon that
# evolves with it. case: (species, level, item, species after with the fix, species after without it). The Fire Stone
# (Vulpix) is the control: it has the Bag's USE entry on every ROM, so it evolves on both.
STONE_USE_CASES = {
    "fire_stone": (37, 20, 82, 38, 38),         # Vulpix + Fire Stone -> Ninetales on both builds (control)
    "ice_stone": (739, 20, 606, 740, 739),      # Crabrawler + Ice Stone -> Crabominable
    "cracked_pot": (854, 20, 624, 855, 854),    # Sinistea + Cracked Pot -> Polteageist
    "galarica_cuff": (1050, 20, 631, 80, 1050),  # Slowpoke + Galarica Cuff -> Slowbro
    "galarica_wreath": (1050, 20, 633, 199, 1050),  # Slowpoke + Galarica Wreath -> Slowking
    "sweet_apple": (840, 20, 641, 842, 840),    # Applin + Sweet Apple -> Appletun
    "tart_apple": (840, 20, 642, 841, 840),     # Applin + Tart Apple -> Flapple
    "auspicious_armor": (935, 20, 646, 936, 935),  # Charcadet + Auspicious Armor -> Armarouge
    "malicious_armor": (935, 20, 653, 937, 935),   # Charcadet + Malicious Armor -> Ceruledge
    "dragon_scale": (102, 20, 235, 103, 102),   # Exeggcute + Dragon Scale -> Exeggutor, form 1 (record target 1057)
}
STONE_USE_FORM = {"dragon_scale": 1}            # the form after the evolution with the fix (Exeggutor 103, form 1)
# petilil-hisuian-lilligant (fix.toml [[code]], arm9 0x74148): Petilil Lv 10 holding a Black Belt (241) at 12:00, one
# Rare Candy. Species/form/ability after the evolution with the fix (Hisuian Lilligant: 549, form 1, Hustle 55) and
# without it (the hack: 548 = Petilil, form 1).
PETILIL_EVO = {"species": 548, "level": 10, "item": 241, "candy": 50,
               "fixed": {"species": 549, "form": 1, "ability": 55}, "original": {"species": 548, "form": 1}}
# battle-faint-cry (battle-faint-cry.listing): Faint_Run, client command 21's per-frame faint routine, and its
# state byte; the faint cry goes through the hack's cry routine, the faint sound through PlaySEWithPan; every
# sequence start through NNS_SndArcPlayerStartSeqEx (arm9; the sequence number is its stack argument).
FAINT_RUN = 0x0222CB7C              # the [[code]] region battle-faint-cry-faint-run: (client r0, battler r1)
FAINT_STATE = 0x02255EDD            # Faint_Run's state (FaintState + 1): 0 prepare, 1 wait for the cry, ... 5
CRY_PLAY = 0x02006898               # (mode, species, pan, volume, [sp] heap, [sp+4] delay, [sp+8] form)
PLAYSE_PAN = 0x02005F3C             # PlaySEWithPan(seq, pan)
FAINT_SEQ_START = 0x02006B64        # NNS_SndArcPlayerStartSeqEx (seq at [sp])
FAINT_CRY_MODE, FAINT_PAN, SEQ_PV, SEQ_POKE_DEAD3 = 5, 117, 2, 1795
FAINT_CASES = {   # case: (party from slot 0: (species, level, moves, HP or None), foe, expected faints as
    #                   (side, species or None = any))
    "wild": ([(25, 100, [85], None)], ("wild", 129, 5, [150]), [("foe", 129)]),        # Thunderbolt on Magikarp
    "player": ([(129, 5, [150], 1)], ("wild", 19, 5, [33]), [("player", 129)]),         # Rattata's Tackle; flee
    "explosion": ([(76, 100, [153], None)], ("wild", 143, 5, [150]), [("foe", 143), ("player", 76)]),
    "trainer": ([(150, 100, [94], None)], ("trainer", 252), [("foe", None)]),           # every foe Pokemon
    "double": ([(383, 100, [257], None)], ("double", 252), [("foe", None), ("foe", None)]),  # TrainerBattle
}   # 252 252: a double battle against both Lv22 Pokemon of trainer 252; Groudon's Heat Wave hits both foes
# battle-hit-sound (battle-hit-sound.listing): command 8 (BattleAct_MoveDamage) and its step 0, where the fix
# plays the hit sound; every sequence start goes through NNS_SndArcPlayerStartSeqEx (arm9), whose sequence
# number is the stack argument; PlaySE's call of it returns at 0x02006006 (r0: 1 = started).
HIT_ACTION = 0x02204CF0             # (client r0, step* r1, args* r2): args[1] = effectiveness class
HIT_STEP0 = 0x02204D0E              # the [[code]] region battle-hit-sound-step0
SEQ_START = 0x02006B64              # NNS_SndArcPlayerStartSeqEx (seq at [sp])
PLAYSE_SEQ_RETURN = 0x02006006      # PlaySE -> 0x02005FCC: after its bl to SEQ_START
HIT_SOUNDS = {1: 1790, 2: 1788, 3: 1789}   # class -> SEQ_SE_DP_KOUKA_M / _H / _L (HeartGold's hit sounds)
HIT_FOES = {   # case: (lead move slot, wild species, its level, its moves, expected class)
    "normal": (0, 143, 70, [150], 1),          # Tackle on Snorlax (Splash)
    "super": (1, 130, 40, [150], 2),           # Thunderbolt on Gyarados
    "not_very": (0, 95, 40, [150], 3),         # Tackle on Onix
}
HIT_LEAD = (25, 50, [33, 85])                  # Pikachu Lv50: Tackle, Thunderbolt
# antipiracy (antipiracy.listing): the six DS Protect entry points in overlay 114 and their genuine values
ANTIPIRACY_ENTRIES = {0x02263A64: 0, 0x02263B4C: 1, 0x02263C34: 0, 0x02263D1C: 1, 0x02263E04: 0, 0x02263ECC: 1}


def _fix_expect_bytes(fix_id, region_id):
    """A [[code]] region's expect (halfwords) as the bytes in memory (little-endian per halfword)."""
    import tomllib
    with open(WORK / "patches" / fix_id / "fix.toml", "rb") as f:
        entry = next(e for e in tomllib.load(f)["code"] if e["id"] == region_id)
    return b"".join(int(hw, 16).to_bytes(2, "little") for hw in entry["expect"].split())


# push {r4-r10, lr}; sub sp, sp, #0x80: the entries' original first 8 bytes (all six regions expect the same)
ANTIPIRACY_PROLOGUE = _fix_expect_bytes("antipiracy", "antipiracy-ov114-0x864")
# font-glyphs: the codes the fix restores and the fonts whose width tables the field keeps in RAM
FONT_CODES = (0x01AF, 0x01B4, 0x01B5)      # … “ ”
FONT_RAM = (0, 1, 4)                       # font 2 is not loaded in the field
FONT_WIDTHS = {"fixed": {0: 6, 1: 6, 4: 7}, "original": {0: 12, 1: 12, 4: 13}}
# text-speed: Options bits 2-3 (1 = FAST; native.c fast())
TEXT_SPEED_MSG = (457, 123)         # a field message of the text-speed corpus (work/notes/text_speed_harness.md)
TEXT_WINDOW = (8, 150, 232, 186)    # the field message window's text area (top screen), without the page arrow
TEXT_SPEED_FRAMES = 400

# Graphics crops (screenshot coordinates, 256x384: bottom screen from y 192). A graphics fix is 'fixed' when its
# crop is the approved one (and not the Chinese ROM's), 'original' when it equals the Chinese ROM's crop.
CROPS = {
    "naming-tabs": (20, 246, 240, 276),          # naming screen: the four tabs and the BACK / OK buttons
    "type-icon-summary": (7, 201, 41, 215),      # summary skills page: the first move's type icon
    "type-icon-battle": (16, 247, 49, 261),      # battle FIGHT menu: the first move's type icon
    "title-subtitle": (96, 98, 250, 128),        # title screen under the 起源心金 logo: 'Origin HeartGold'
    # added 2026-10-09 (step 1 of the suite upgrade); pending until the user approves them
    "bag-hm": (30, 249, 56, 262),                # bag, TM pocket with HM01 first: the HM label of the first slot
    "chain-logger-bar": (136, 366, 192, 384),    # Chain Logger (Key Items -> USE): the bar's (X) INFO plate (the scrolling
    #                                              background shows between the plates, so one plate only)
    "dex-header": (56, 214, 218, 246),           # Pokedex opened from the field: the JOHTO POKeDEX plate
    "dex-type-badge": (150, 62, 188, 80),        # Pokedex entry of the first seen Pokemon: its type badge
    "trainer-card-back": (186, 258, 212, 274),   # trainer card, back: the L unit of LINK BATTLES
    "pokegear-weekday": (138, 42, 188, 58),      # Pokegear top screen: the weekday (clock pinned to a Friday)
    "yes-no": (206, 279, 256, 332),              # field SAVE prompt: the touch-screen YES / NO buttons
    "summary-status": (216, 48, 236, 59),              # summary of a poisoned Pokemon: the status icon
    "battle-status": (152, 112, 186, 126),       # battle, poisoned lead: the status icon on the HP box
    "weather-banner": (172, 304, 206, 318),      # battle in sun (wild Groudon, Drought): the banner on FIGHT
    "battle-panel-labels": (186, 368, 254, 383),  # battle INFO panel: the SWAP / EXIT key hints
    "pokeathlon-label": (80, 84, 176, 97),       # Pokeathlon event instructions (Hurdle Dash): POKeATHLON
}
# The digests live in emu_fixes_crops.json: 'approved' (sha256 of each crop's RGB pixels on the fixed build, the
# images looked at and approved by the user) and 'pending' (captured, not yet approved: judged 'pending' on the
# fixed ROM and not failing the run). Only the digests are in git: the crop images are game graphics.
CROP_DIGESTS = TOOLS / "emu_fixes_crops.json"


def load_crop_digests(path=None):
    return json.loads(Path(path or CROP_DIGESTS).read_text(encoding="utf-8"))


_DIGESTS = load_crop_digests()
APPROVED = _DIGESTS["approved"]
PENDING = _DIGESTS["pending"]       # crop -> {fix, screen}
# battle-message-error-marker (battle-message-error-marker.listing): the battle formatter's error paths of the
# Pokemon-name tags, original four AddChar calls (0x02225B16, 0x02225B4A), fixed one loop (bl at 0x02225B24).
# A character appended by String_AddChar from a return address in this range is the marker. The scenario
# forces one invalid reference (the hack's own sources, D-2285, are fixed by battle-message-references).
STRING_ADD_CHAR = 0x02026FDC
BUFFER_MON_NAME2 = 0x022259C4       # nickname helper (r0 = the Pokemon reference): forced to 0 once
ERROR_MARKER_PATHS = (0x02225B16, 0x02225B6C)
ERROR_MARKER = {"fixed": (0x01B9, 0x012F, 0x0156, 0x0156, 0x0153, 0x0156, 0x01BA, 0x01DE),   # "(Error) "
                "original": (0x01B9, 0x0CED, 0x0BDD, 0x01BA)}                                 # "(错误)"
ERROR_MARKER_MAP = (28, 1326, 80)   # Route 24, on the path south of Nugget Bridge
ERROR_MARKER_TRAINER = 960          # Camper Ward: Nuzleaf (Quick Claw), Luvdisc
ERROR_MARKER_LEAD = (264, 50, 267)  # Linoone Lv50 that knows only Nature Power
NARC_BATTLE_STRING = 277
# battle-message-references (battle-message-references.listing): the client's message printers, bank 1 with
# variants (r1 = base id, r2 = {variant battler, params...}) and bank 2 (r1 = id, r2 = params).
PRINT_BANK1 = 0x02225EA8
PRINT_BANK2 = 0x022257F4
INFATUATION_MSG = 452               # 1#452-455: {0} (variant) fell in love with {1}, every turn
ATTRACT_LEAD = (128, 50, 150)       # Tauros (male only) Lv50, Splash
ATTRACT_WILD = (113, 30, 213)       # wild Chansey (female only) Lv30 that knows only Attract
TITLE_FRAME = 2400                  # frames after power-on (intro movie); START then shows the title screen
# safari-no-wild-double (safari-no-wild-double.listing): the walk/surf wild encounter in overlay 2. The hack's
# random double roll takes rand() % 4 (rand returns at SAFARI_ROLL); SAFARI_SETUP_DONE runs right after the setup
# choice with the BattleSetup * at [sp+0x2C], the random-double flag at [sp+0x10] and the Safari / Contest flags
# at [sp+0x1C] / [sp+0x18].
SAFARI_ROLL = 0x022470CC
SAFARI_SETUP_DONE = 0x02247144
SAFARI_BALLS_OFFSET = 0x78         # LocalFieldData + 0x78: u16 Safari Balls (arm9 0x0203AEB0, read at 0x022486DE)
SAFARI_GRASS = (9, 1047, 332)       # Route 1, tall grass below route1_path_2mons.sav's spot (two Pokemon that fight)
SAFARI_FLAG = 0x967                 # sys flag: in the Safari Zone game (arm9 0x02065B08)
SAFARI_ENTER = (("SetVar", 0x40E3, 1), ("SafariZoneAction", 0, 0))   # the gate (script file 119, L2135-L2141)
SAFARI_GRASS_IN = (357, 48, 40)     # Safari Zone: tall grass x 46-50 in the area block at 32,32 (this save)
SAFARI_CASES = (("wild", False, 3), ("safari", True, 2))   # case, enter the Safari Zone, tiles paced
BATTLE_DOUBLE_WILD = 0x4A           # BattleSetup_New(11, 0x4A): the double setup the hack's roll builds
BATTLE_SAFARI = 0x20                # the Safari setup's battle type (arm9 0x02050DBC; observed 2026-10-09)

# type-change-message (type-change-message.listing): the hack's battle-message formatter in overlay 14
TC_SET_STRING = 0x02225EC4          # ms_set_std: bl GetMsg, r1 = the side's string id in battle_string bank 1
TC_SET_STRING_CODE = bytes.fromhex("e5f53cfe")
TC_WORDS_END = 0x02225C00           # the word expander 0x02225A3C returns: r5 = the finished String
TC_WORDS_END_CODE = bytes.fromhex("05b0f0bd")
TC_TYPE_NAME = 0x0200C084           # BufferTypeName(fmt, slot, type): a027 bank 724
TC_TYPE_CASE_RETURN = 0x02225B6A    # return address of the fix's bl BufferTypeName (the copy's 'b tail')
TC_TYPE_BANK, TC_MOVE_BANK = 724, 739
TC_IDS = range(1212, 1220)          # 'became the {type} type!' x4 sides, 'the {type} type was added' x4 sides
TC_BATTLES = {
    # name: (lead species, level, moves, ability, wild species, level, its moves, the new type, the move)
    "color_change": (352, 100, [150], 16, 16, 50, [16], 2, 16),   # Kecleon (Color Change) hit by Gust: Flying
    "soak": (150, 100, [487], None, 74, 50, [150], 11, 487),       # Mewtwo's Soak on a wild Geodude: Water
    "protean": (658, 100, [98], 168, 213, 100, [150], 0, 98),      # Greninja (Protean) uses Quick Attack: Normal
}
# cute-charm-infatuation (cute-charm-infatuation.listing): the Cute Charm handler's call that builds the infatuation's
# continuation (bl 0x02225520 -> bl 0x022251D0), and the battle records: the table of record pointers by Pokemon id,
# the infatuation entry (condition 7: bpp+0x38+7*8) and the gender byte
CUTE_CHARM_CONT_CALL = 0x02232AD2
CUTE_CHARM_CONT_OUT = 0x02232AD6    # right after that call: [sp+4], [sp+8] = the continuation it built
BPP_TABLE, BPP_TABLE_OFF = 0x02255BAC, 0x1D0      # [[BPP_TABLE] + BPP_TABLE_OFF + 4 * id] = battle record
BPP_LOVE, BPP_ABILITY, BPP_SEX = 0x70, 0x16, 0x239
CUTE_CHARM, TACKLE, SPLASH = 56, 33, 150
NIDOKING, NIDOQUEEN = 34, 31        # male only / female only: the genders are fixed by the species
CUTE_CHARM_TURNS = 10               # Tackle on a Cute Charm holder: 50 % per contact in the hack (0x0223ACDC)
LOVE_FELL = (444, 445, 446, 447)    # battle_string bank 1: 'fell in love!' (Cute Charm, Attract)
LOVE_TURN = (452, 453, 454, 455)    # the per-turn infatuation line
LOVE_IMMOBILE = (456, 457, 458, 459)  # 'is immobilized by love!'
# battle-party-status-sync (battle-party-status-sync.listing): the four party-screen loops' calls (bl BPP_GetSrcData
# -> bl BPP_SyncSickToPP), and the arm9 status-icon routine every party screen calls for each Pokemon it draws
HEALBELL_LIST_CALLS = {0x022027E6: "pokemon", 0x02202B82: "bag target", 0x02203DC6: "foe fainted", 0x02204066: "forced"}
STATUS_ICON = 0x0208A200            # GetMonStatusIconId(mon): r0 = the party screen's copy of the Pokemon
HEALBELL_MAP = (28, 1326, 80)       # where the scenario stands; the battle is a scripted TrainerBattle
HEALBELL_TRAINER = 6                # Starly Lv4 / Rattata Lv5: simple native moves, no first-turn Fake Out
HEAL_BELL, CHANSEY = 215, 113
HEALBELL_BENCH = {1: 0x08, 2: 0x40, 3: 0x10}      # party slot -> status before the battle: PSN, PAR, BRN
HEALBELL_CURES = (336, 380, 360)    # battle_string bank 1: 'cured of its poisoning', 'of paralysis', 'burn was healed'
# faint-waits-for-hp-bar (faint-waits-for-hp-bar.listing): Faint_Run, what client command 21 runs each frame of a
# faint; at its first call the HP bar of the fainting Pokemon must be at 0 (HpBarDone 1, the bar's value 0 and
# its HP field the new HP) with the fix, still draining (HpBarDone 0, value != 0, HP field the HP before the
# hit) without it. The HP bars: [HPBAR_ROOT] + 0x2AC + 0x3C * index, {value, hp, max hp, damage} at +0.
FAINT_RUN = 0x0222CB7C
HPBAR_DONE = 0x02252D3E
HPBAR_ROOT = 0x02255C74
HPBAR_ARRAY, HPBAR_SIZE = 0x2AC, 0x3C
# the two multi-hit KOs: (who faints, our lead species / level / moves, wild species / level / moves); Fury Cutter
# (210) hits twice in the hack and its first hit KOs here. Our side's move is Splash (150) in the second one.
MULTIHIT_CASES = (("enemy", 123, 50, [210], 19, 20, None),
                  ("player", 129, 10, [150], 123, 50, [210]))
ENEMY_HP_ROW = (37, 50, 99, 43)     # enemy HP box: label pixel x, bar x from-to, row y (top screen)
# battle-message-variant (battle-message-variant.listing): the client's bank-1 printer (r1 = base id, r2 = {variant
# battler, params...}). A line's form (own / wild / foe's) is picked from the variant battler; it must be the
# Pokemon in the template's prefixed slot ({0} for every line below). One wild battle per case at the Cherrygrove
# Pokemon Center: (name, the player's lead (species, level, moves, item), the wild Pokemon (species, level, moves,
# item), the line, how many turns at most). Battler 1 = the lead, 13 = the wild Pokemon.
VARIANT_PRINT_BANK1 = 0x02225EA8
DESTINY_KNOT = 280
VARIANT_CASES = (
    ("knot_on_player", (128, 50, [150], DESTINY_KNOT), (113, 30, [213], None), 448, 2),   # Destiny Knot: wild in love
    ("knot_on_wild", (113, 50, [213], 0), (128, 30, [150], DESTINY_KNOT), 448, 2),        # ... the player's in love
    ("mean_look", (94, 50, [212], 0), (19, 10, [150], None), 1180, 1),                    # 'can no longer escape'
    ("protect", (128, 50, [33], 0), (19, 10, [182], None), 706, 2),                       # 'protected itself'
    ("drain", (128, 30, [202], 0), (19, 35, [33], None), 1220, 3),                        # 'had its energy drained'
    ("immune", (128, 50, [33], 0), (92, 10, [150], None), 288, 1),                        # Normal move on a Ghost
    ("already_poisoned", (128, 50, [92], 0), (19, 40, [150], None), 340, 4),              # Toxic again
    ("ohko_fails", (128, 10, [32], 0), (19, 40, [150], None), 296, 1),                    # Horn Drill, higher level
    ("roar_vs_ingrain", (128, 5, [46], 0), (43, 40, [275], None), 1000, 1),               # Roar after Ingrain
    ("gravity", (35, 50, [356], 0), (16, 40, [19], None), 1468, 2),                       # Gravity during Fly
)

# pryce-weather-rule (pryce-weather-rule.listing): Pryce's challenge, event-script file 928 script 1, bank 613
PRYCE_MAP = (140, 7, 5)             # Mahogany Gym, Pryce's room, below Pryce (object 0 at 7,4; hide flag 750)
PRYCE_HIDE_FLAG = 750
PRYCE_SCRIPT = (928, 0, 613)        # run_script file, index (script 1), message bank
PRYCE_MSG0_ARG = 64                 # L62 NPCMsg 0 (the rule): its argument byte, where the script pointer is
PRYCE_BATTLE = 801                  # L801 TrainerBattle 32, 32: the check passed
PRYCE_REFUSED_MSG = 14              # L1083 NPCMsg 14: the rule again, no battle
NPC_MSG = 0x021EE288                # overlay 1: script command 45 (NPCMsg), r0 = script context, [r0+8] -> argument
PRYCE_CASES = {
    # name: ([(species, ability, egg)] for party slots 2.., fixed verdict, original verdict). Slots 0-1 stay the
    # save's (Charmeleon, Butterfree: no weather Ability, not among the 28); slot 1 is not edited in RAM (the
    # game rewrites part of it every frame in this save, which would make an edit there a Bad Egg)
    "charizard_blaze": ([(6, 66, False)], "battle", "refused"),
    "probopass_sturdy": ([(476, 5, False)], "battle", "refused"),
    "politoed_damp": ([(186, 6, False)], "battle", "refused"),
    "politoed_drizzle": ([(186, 2, False)], "refused", "refused"),
    "ninetales_drought": ([(38, 70, False)], "refused", "refused"),
    "tyranitar_sand_stream": ([(248, 45, False)], "refused", "refused"),
    "abomasnow_snow_warning": ([(460, 117, False)], "refused", "refused"),
    "egg_politoed_drizzle": ([(186, 2, True)], "battle", "battle"),        # PlayerHasSpecies skips eggs too
    "vanilluxe_snow_warning_slot6": ([(5, 66, False)] * 3 + [(584, 117, False)], "refused", "battle"),
}


# --------------------------------------------------------------------------------------------- helpers
_CHARS = {}


def decode(raw: bytes) -> str:
    """Game-font u16 codes -> text (charmap_en.tsv); unknown codes as [xxxx]; stops at 0xFFFF."""
    if not _CHARS:
        for line in CHARMAP.read_text(encoding="utf-8").splitlines():
            if line.startswith("#") or "\t" not in line:
                continue
            code, text = line.split("\t", 1)
            _CHARS[int(code, 16)] = text
    out = []
    for (w,) in struct.iter_unpack("<H", raw[:len(raw) // 2 * 2]):
        if w == 0xFFFF:
            break
        out.append(_CHARS.get(w, f"[{w:04x}]"))
    return "".join(out)


def codes(raw: bytes) -> list:
    out = []
    for (w,) in struct.iter_unpack("<H", raw[:len(raw) // 2 * 2]):
        if w == 0xFFFF:
            break
        out.append(w)
    return out


def file_sha1(path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def file_sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def crop_digest(img, box) -> str:
    return hashlib.sha256(img.convert("RGB").crop(box).tobytes()).hexdigest()


def ink_columns(img, box, threshold=250) -> list:
    """Columns of box (x0, y0, x1, y1) that hold a dark pixel (R+G+B below threshold): text ink."""
    x0, y0, x1, y1 = box
    rgb = img.convert("RGB")
    return [x for x in range(x0, x1) if any(sum(rgb.getpixel((x, y))) < threshold for y in range(y0, y1))]


def column_distance(cols, min_gap=10):
    """Right edges of the last two ink blocks separated by a gap of at least min_gap columns: (iv, ev)."""
    if not cols:
        return None
    ev_right = cols[-1]
    i = len(cols) - 1
    while i > 0 and cols[i] - cols[i - 1] < min_gap:
        i -= 1
    if i == 0:
        return None
    return cols[i - 1], ev_right


def site_of(lr):
    """The NAMING_SITES key of a call that returns to lr (Thumb bl: return = bl + 4, bit 0 set)."""
    return (lr & ~1) - 4


def nickname(raw236: bytes) -> list:
    """Nickname character codes, terminated by the game's 0xFFFF marker."""
    import emu_harness as E
    result = []
    for code in E.decode_pokemon(raw236)["nickname"]:
        if code == 0xFFFF:
            break
        result.append(code)
    return result


def scripted(h, *cmds, settle=300):
    """Run commands from the field; a sentinel var tells when they have finished. Returns the sentinel check."""
    import emu_harness as E
    h.set_var(E.SENTINEL_VAR, 0)
    prog = E.script_bytes(("LockAll",), *cmds, ("SetVar", E.SENTINEL_VAR, 0x5A5A), ("ReleaseAll",), ("End",))
    h.run_script(program=prog, settle=settle)
    return lambda: h.get_var(E.SENTINEL_VAR) == 0x5A5A


def type_name(h, done, max_presses):
    """In the naming screen: A until the screen closes (the cursor starts on the first key, and moves to OK
    when the name is full), then, if it is still open, START (cursor to OK) and A."""
    presses = 0
    while not done() and presses < max_presses:
        h.press("A", after=40)
        presses += 1
    if not done():
        h.press("START", after=40)
        for _ in range(6):
            if done():
                break
            h.press("A", after=150)
    h.step(120)
    return {"a_presses": presses, "closed": bool(done())}


class NamingCalls:
    """maxLen (r3) of every naming-screen call, attributed to its call site."""

    def __init__(self, h):
        self.rows = []
        h.on_exec(CREATE_ARGS, lambda m: self._add(m, "CreateArgs"))
        h.on_exec(CALL_TASK_NAMING, lambda m: self._add(m, "CallTask"))

    def _add(self, m, fn):
        site = site_of(m.reg.lr)
        self.rows.append({"fn": fn, "site": NAMING_SITES.get(site, (f"{site:#010x}",))[0], "max_len": m.reg.r3,
                          "frame": m.frame})

    def by_site(self):
        out = {}
        for r in self.rows:
            if r["site"].startswith("namelen-"):
                out.setdefault(r["site"], set()).add(r["max_len"])
        return {k: sorted(v) for k, v in out.items()}


def screenshot(h, name, crops=(), hold=0):
    """Screenshot plus the digests (and saved images) of the given CROPS keys. hold > 0: then step that many
    frames one by one; a crop that changes meanwhile is listed in 'unstable' (an animation in the box: its digest
    would depend on the frame, and the judge calls it unclear)."""
    path = h.screenshot(name)
    img = h.emu.screenshot()
    out = {"screenshot": str(path)}
    for key in crops:
        out.setdefault("crops", {})[key] = crop_digest(img, CROPS[key])
        img.convert("RGB").crop(CROPS[key]).save(h.out / f"{name}_{key}_crop.png")
    if hold and crops:
        unstable = set()
        for _ in range(hold):
            h.step(1)
            later = h.emu.screenshot()
            unstable |= {k for k in crops if crop_digest(later, CROPS[k]) != out["crops"][k]}
        out["unstable"] = sorted(unstable)
    return out, img


# --------------------------------------------------------------------------------------------- scenarios
def observe_naming(h):
    """Field (full_bag_6mons.sav): the script commands NamePlayer, NameRival and NicknameInput (party slot 0)
    open the naming screen; A is pressed until it closes, so the stored name shows how many characters the
    screen took and which codes the first key types."""
    calls = NamingCalls(h)
    ime = []
    h.on_exec(NAMING_IME_PATH, lambda m: ime.append(m.frame))
    obs = {}
    done = scripted(h, ("NamePlayer", 0x8000))
    shot, _ = screenshot(h, "naming_player_open", crops=("naming-tabs",))
    obs["player"] = dict(shot, **type_name(h, done, 14))
    name = h.read(h.array(1) + 4, 16)          # PlayerProfile name, u16[8] (save array 1 after the 4-byte Options)
    obs["player"].update(codes=codes(name), text=decode(name))
    done = scripted(h, ("NameRival", 0x8000))
    obs["rival"] = type_name(h, done, 14)
    done = scripted(h, ("NicknameInput", 0, 0x8001))
    obs["nickname"] = type_name(h, done, 14)
    nick = nickname(h.read(h.array(2) + 8, 236))
    obs["nickname"].update(codes=nick, text=decode(struct.pack(f"<{len(nick)}H", *nick)))
    obs["max_len"] = calls.by_site()
    obs["ime_path_runs"] = len(ime)
    return obs


def observe_newgame(h):
    """Blank battery: power on, the title screen (crop), New Game with NO INFO NEEDED, A through Oak's speech
    until the outfit chooser (overlay 58) is shown; its list strings are read where the game reads them."""
    import ndspy.rom
    ov = ndspy.rom.NintendoDSRom.fromFile(str(h.rom)).loadArm9Overlays([58])[58]
    sig = bytes(ov.data[:16])               # the overlay's first code bytes: resident or not
    calls = NamingCalls(h)
    reads = set()

    def on_read(addr, size):
        # the RAM is shared with other overlays: count reads only while overlay 58 is resident
        try:
            if h.read(OV58, 16) == sig:
                reads.add(addr & ~1)
        except Exception:
            pass
    h.emu.memory.register_read(OV58_STRINGS[0], on_read, size=OV58_STRINGS[1] - OV58_STRINGS[0])
    obs = {}
    h.step(TITLE_FRAME)
    h.press("START", after=400)        # skips the intro movie to the title screen
    shot, _ = screenshot(h, "newgame_title", crops=("title-subtitle",))
    obs["title"] = shot
    for i in range(160):
        if h.read(OV58, 16) == sig:
            obs["chooser_after_presses"] = i
            break
        h.touch(130, 152, after=4)          # NO INFO NEEDED on the controls-info menu (harmless elsewhere)
        h.press("A", after=56)
    else:
        obs["error"] = "the outfit chooser (overlay 58) never loaded"
        obs["max_len"] = calls.by_site()
        return obs
    h.step(90)
    shot, _ = screenshot(h, "newgame_outfit_chooser")
    obs["chooser"] = shot
    ptrs = list(struct.unpack("<3I", h.read(OV58_ITEM_PTRS, 12))) + [h.u32(OV58_OK_LITERAL)]
    obs["items"] = [{"ptr": p, "text": decode(h.read(p, 32)), "in_original_slots":
                     OV58_ORIGINAL_SLOTS[0] <= p < OV58_ORIGINAL_SLOTS[1]} for p in ptrs]
    h.emu.memory.register_read(OV58_STRINGS[0], None, size=OV58_STRINGS[1] - OV58_STRINGS[0])
    # an item string the game read while building the list: its first code unit was read
    obs["read_by_the_game"] = [i["text"] for i, p in zip(obs["items"], ptrs) if p in reads]
    obs["reads"] = len(reads)
    obs["max_len"] = calls.by_site()
    return obs


def observe_pcbox(h):
    """Cherrygrove Pokemon Center: the PC (std script 2010), A until the box screen (overlay 16) is up; the
    top screen shows party Pokemon 1 (full_bag_6mons.sav: Charmeleon, 10 letters, before the gender icon)."""
    h.run_script(script_id=PC_STD_SCRIPT, settle=60)
    for i in range(16):
        h.press("A", after=80)
        if h.read(PCBOX_TEMPLATES, 3) == bytes([4, 8, 5]):
            break
    h.step(120)
    shot, img = screenshot(h, "pcbox_top")
    tmpl = h.read(PCBOX_TEMPLATES, 0x18 * 8)
    rgb = img.convert("RGB")
    x0, y0, x1, y1 = NAME_ROW
    ink = [(x, y) for x in range(x0, x1) for y in range(y0, y1) if sum(rgb.getpixel((x, y))) < 300]
    return dict(shot, a_presses=i + 1, template=tmpl[:8].hex(), name_window_width=tmpl[3],
                base_tiles=[int.from_bytes(tmpl[8 * k + 6:8 * k + 8], "little") for k in range(9)],
                ink_columns_x120_127=len(ink_columns(img, NAME_BOX, threshold=300)),
                name_ink_pixels=len(ink), name_ink_right=max((x for x, _ in ink), default=None))


def observe_ivev(h):
    """Party -> summary of slot 0 -> skills page (RIGHT) -> L: the IV/EV panel. Hooks the x of the IV numbers
    and of the 'IVs' header; measures, per stat row, the distance between the IV and EV columns' right edges."""
    import emu_harness as E
    iv_x, header_x = [], []
    h.on_exec(IVEV_IV_CALL, lambda m: iv_x.append(m.reg.r2))
    h.on_exec(IVEV_HEADER_CALL, lambda m: header_x.append(m.reg.r3))
    h.touch(*E.FIELD_MENU["pokemon"], frames=12, after=150)
    h.touch(*E.PARTY_SLOTS[0], frames=12, after=60)
    h.touch(*E.PARTY_SUMMARY, frames=12, after=150)
    h.press("RIGHT", after=60)
    shot, _ = screenshot(h, "ivev_skills", crops=("type-icon-summary",))
    h.press("L", after=90)
    panel, img = screenshot(h, "ivev_panel")
    rows = []
    for y0, y1 in IVEV_ROWS:
        edges = column_distance(ink_columns(img, (IVEV_X[0], y0, IVEV_X[1], y1)))
        rows.append(None if edges is None else edges[1] - edges[0])
    return {"skills": shot, "panel": panel, "iv_x": sorted(set(iv_x)), "iv_calls": len(iv_x),
            "header_x": sorted(set(header_x)), "iv_ev_distance": rows}


def observe_antipiracy(h):
    """Continue (overlay 115) and field start (overlay 1), then the bag and the party (field exit and start
    again): every call of the six DS Protect entries, the bytes there, whether the check body ran, and the
    value each call returned (read at its return address)."""
    import emu_harness as E
    log = h.__dict__["_antipiracy_log"]
    h.open_bag()
    h.step(60)
    h.press("B", after=300)
    h.touch(*E.FIELD_MENU["pokemon"], frames=12, after=200)
    h.press("B", after=300)
    h.step(120)
    entries = {}
    for row in log:
        e = entries.setdefault(f"{row['entry']:#010x}", {"calls": 0, "returns": [], "body_runs": 0, "code": set()})
        if row["kind"] == "entry":
            e["calls"] += 1
            e["code"].add(row["code"])
        elif row["kind"] == "body":
            e["body_runs"] += 1
        else:
            e["returns"].append(row["r0"])
    for e in entries.values():
        e["code"] = sorted(e["code"])
        e["returns"] = sorted(set(e["returns"]))
    return {"entries": entries}


def antipiracy_hooks(h):
    """Installed before boot (Continue runs three of the entries)."""
    log = h.__dict__.setdefault("_antipiracy_log", [])
    returns = {}
    for entry in ANTIPIRACY_ENTRIES:
        def on_entry(m, entry=entry):
            code = m.read(entry, 8)
            if code != ANTIPIRACY_PROLOGUE and code[4:] != bytes.fromhex("1eff2fe1"):
                return              # another overlay occupies this RAM: not a DS Protect call
            log.append({"kind": "entry", "entry": entry, "code": code.hex(), "frame": m.frame})
            ret = m.reg.lr & ~1
            if ret not in returns:
                returns[ret] = entry
                m.on_exec(ret, lambda mm, ret=ret: log.append({"kind": "return", "entry": returns[ret],
                                                               "r0": mm.reg.r0, "frame": mm.frame}))

        def on_body(m, entry=entry):
            if m.read(entry, 8) == ANTIPIRACY_PROLOGUE:
                log.append({"kind": "body", "entry": entry, "frame": m.frame})
        h.on_exec(entry, on_entry)
        h.on_exec(entry + 8, on_body)


def _set_friendship(h, slot, value):
    """Block A +0x0C of a party Pokemon (friendship): a shared-core fixture edit (test-only)."""
    h.edit_party_mon(slot, friendship=value)


def _party_mon(h, slot):
    import emu_harness as E
    m = mon_details(h.read(h.array(E.ARR_PARTY) + 8 + 236 * slot, 236))
    return {k: m[k] for k in ("species", "level", "moves", "checksum_ok")}


def observe_evolution(h):
    """EVOLUTION_CASES one after another: create the Pokemon with the hack's generator, set its moves, use a Rare
    Candy (or a Thunder Stone) from the bag and press A through the level-up, the evolution scene and its
    'wants to learn' / forget-a-move flow (A answers 'Forget a move!', picks the first move, Tackle, and
    confirms) until the scene's learn call returns 0, or for the plain level-up until the level-up's learn call
    does. Records every return of the evolution scene's learn call and the Pokemon afterwards."""
    import emu_harness as E
    log = []
    h.on_exec(EVO_LEARN_RETURN, lambda m: log.append(("evo", m.reg.r0, m.u16(m.reg.sp + 0xE))))
    h.on_exec(LEVELUP_LEARN_RETURN, lambda m: log.append(("levelup", m.reg.r0, None)))
    cases = {}
    for name, (species, level, moves, item, friendship, _, _, _) in EVOLUTION_CASES.items():
        h.generate_pokemon(species, level=level)
        slot = h.generated_slot
        h.edit_party_mon(slot, moves=list(moves))
        if friendship is not None:
            _set_friendship(h, slot, friendship)
        before = _party_mon(h, slot)
        del log[:]
        pocket = "items" if item else "medicine"
        h.bag_put_first(item or RARE_CANDY_ITEM, 5, pocket)
        h.open_bag()
        h.bag_pocket(pocket)
        h.touch(*E.BAG_SLOTS[0], frames=12, after=60)
        h.touch(*E.BAG_USE, frames=12, after=60)
        h.touch(*E.PARTY_SLOTS[slot], frames=12, after=120)
        presses, offers = 0, 0
        evolves = EVOLUTION_CASES[name][5] != species
        while presses < 60:
            full = sum(1 for site, r0, _ in log if site == "evo" and r0 == 0xFFFF)
            if name in EVOLUTION_DECLINE and full > offers:
                offers = full              # 'wants to learn', 'already knows four moves', then B on 'Make it
                h.press("A", after=90)     # forget another move?' and A on 'Give up on <move>!'
                h.press("A", after=90)
                h.press("B", after=90)
            h.press("A", after=90)
            presses += 1
            if evolves and any(site == "evo" and r0 == 0 for site, r0, _ in log):
                break                      # the scene asked for the last time: nothing left to learn
            if not evolves and any(site == "levelup" and r0 == 0 for site, r0, _ in log):
                h.step(600)                # no input is needed after the level-up's last move; an extra A
                break                      # in the bag would open the candy's menu
        h.step(300)
        shot = h.screenshot(f"evolution_{name}")
        after = _party_mon(h, slot)
        for _ in range(3):                 # back to the field: bag (and an item menu an extra A opened) closed
            h.press("B", after=120)
        cases[name] = {"before": before, "after": after, "a_presses": presses, "screenshot": str(shot),
                       "evo_calls": [{"r0": r0, "move": mv} for site, r0, mv in log if site == "evo"],
                       "levelup_calls": [r0 for site, r0, _ in log if site == "levelup"]}
    return {"cases": cases}


def observe_trade_evo(h):
    """TRADE_EVO_CASES one after another (full_bag_6mons.sav): create the Pokemon with the hack's generator at the
    level before its evolution level, with one move (Tackle, so no 'wants to learn' question can stop the A
    presses), put a single Rare Candy first in the Medicine pocket, use it from the bag on the new Pokemon and
    press A through the level-up and an evolution scene; then read the Pokemon (species, level, checksum)."""
    import emu_harness as E
    cases = {}
    for name, (species, level, _, _) in TRADE_EVO_CASES.items():
        h.generate_pokemon(species, level=level)
        slot = h.generated_slot
        h.edit_party_mon(slot, moves=[TACKLE_MOVE, 0, 0, 0])
        before = mon_details(h.read(h.array(E.ARR_PARTY) + 8 + 236 * slot, 236))
        h.bag_put_first(TRADE_EVO_CANDY, 1, "medicine")      # one candy: an extra A in the bag uses nothing
        h.open_bag()
        h.bag_pocket("medicine")
        h.touch(*E.BAG_SLOTS[0], frames=12, after=60)
        h.touch(*E.BAG_USE, frames=12, after=60)
        h.touch(*E.PARTY_SLOTS[slot], frames=12, after=120)
        for _ in range(30):                 # level-up messages, stats, 'What? ... is evolving!', the scene
            h.press("A", after=90)
        h.step(300)
        shot = h.screenshot(f"trade_evo_{name}")
        after = mon_details(h.read(h.array(E.ARR_PARTY) + 8 + 236 * slot, 236))
        for _ in range(3):                  # back to the field
            h.press("B", after=120)
        cases[name] = {"before": {k: before[k] for k in ("species", "level", "checksum_ok")},
                       "after": {k: after[k] for k in ("species", "level", "checksum_ok")},
                       "screenshot": str(shot)}
    return {"cases": cases}


def observe_stone_use(h):
    """STONE_USE_CASES one after another (full_bag_6mons.sav): create the Pokemon with the hack's generator, put
    the item first in the Items pocket, open the Bag, select it and take a screenshot of the item menu, then tap
    USE (a tap where USE would be does nothing on a ROM without it), the Pokemon and A through the evolution scene;
    then read the Pokemon (species, level, checksum)."""
    import emu_harness as E
    cases = {}
    for name, (species, level, item, _, _) in STONE_USE_CASES.items():
        h.generate_pokemon(species, level=level)
        slot = h.generated_slot
        h.edit_party_mon(slot, moves=[TACKLE_MOVE, 0, 0, 0])
        before = mon_details(h.read(h.array(E.ARR_PARTY) + 8 + 236 * slot, 236))
        h.bag_put_first(item, 1, "items")
        h.open_bag()
        h.touch(*E.BAG_SLOTS[0], frames=12, after=60)
        menu = h.screenshot(f"stone_use_{name}_menu")
        h.touch(*E.BAG_USE, frames=12, after=60)
        h.touch(*E.PARTY_SLOTS[slot], frames=12, after=120)
        h.step(800)                         # the evolution scene, if any
        for _ in range(4):                  # 'evolved into ...' messages
            h.press("A", after=120)
        h.step(300)
        shot = h.screenshot(f"stone_use_{name}")
        after = mon_details(h.read(h.array(E.ARR_PARTY) + 8 + 236 * slot, 236))
        for _ in range(4):                  # back to the field
            h.press("B", after=120)
        cases[name] = {"before": {k: before[k] for k in ("species", "level", "checksum_ok")},
                       "after": {k: after[k] for k in ("species", "form", "level", "checksum_ok")},
                       "menu": str(menu), "screenshot": str(shot)}
    return {"cases": cases}


def observe_petilil_evo(h):
    """Petilil Lv 10 holding a Black Belt (clock pinned to 12:00, CLOCKS), one move (Tackle: the evolution moves are
    learned without a question), one Rare Candy from the bag, A through the level-up and the evolution scene; then
    the Pokemon (species, form, held item, ability, level, checksum)."""
    import emu_harness as E
    c = PETILIL_EVO
    h.generate_pokemon(c["species"], level=c["level"], item=c["item"])
    slot = h.generated_slot
    h.edit_party_mon(slot, moves=[TACKLE_MOVE, 0, 0, 0])
    before = mon_details(h.read(h.array(E.ARR_PARTY) + 8 + 236 * slot, 236))
    h.bag_put_first(c["candy"], 1, "medicine")
    h.open_bag()
    h.bag_pocket("medicine")
    h.touch(*E.BAG_SLOTS[0], frames=12, after=60)
    h.touch(*E.BAG_USE, frames=12, after=60)
    h.touch(*E.PARTY_SLOTS[slot], frames=12, after=120)
    for _ in range(30):
        h.press("A", after=90)
    h.step(300)
    shot = h.screenshot("petilil_evo")
    after = mon_details(h.read(h.array(E.ARR_PARTY) + 8 + 236 * slot, 236))
    for _ in range(3):
        h.press("B", after=120)
    keys = ("species", "form", "item", "ability", "level", "checksum_ok")
    return {"before": {k: before[k] for k in keys}, "after": {k: after[k] for k in keys}, "screenshot": str(shot)}


def observe_font(h):
    """In the field: the width tables of the fonts the game keeps in RAM (0, 1, 4), found by their first 0x1A0
    bytes (which the fix does not touch), and the widths the text printer reads for … “ ”."""
    import ndspy.narc
    import ndspy.rom
    rom = ndspy.rom.NintendoDSRom.fromFile(str(h.rom))
    narc = ndspy.narc.NARC(rom.getFileByName("a/0/1/6"))
    ram = h.read(0x02000000, 0x400000)
    out = {}
    for fi in FONT_RAM:
        d = narc.files[fi]
        _, wo, cnt = struct.unpack_from("<III", d, 0)
        prefix = bytes(d[wo:wo + 0x1A0])
        hits = []
        i = ram.find(prefix)
        while i >= 0:
            hits.append(i)
            i = ram.find(prefix, i + 1)
        out[str(fi)] = {"tables_in_ram": [f"{0x02000000 + i:#010x}" for i in hits],
                        "widths": sorted({tuple(ram[i + c - 1] for c in FONT_CODES) for i in hits})}
    return {"fonts": out}


def observe_textspeed(h):
    """One field message printed with the Options text speed NORMAL (bits 2-3 = 0) and FAST (1): the frame,
    counted from the script start, of the last change inside the message window's text area (page 1 complete;
    the blinking page arrow is outside the crop)."""
    import emu_harness as E
    out = {}
    for mode, value in (("normal", 0), ("fast", 1)):
        opt = h.array(1)
        h.w16(opt, (h.u16(opt) & ~0x000C) | (value << 2))
        saved = h.get_var(E.SENTINEL_VAR)
        h.set_var(E.SENTINEL_VAR, 0)
        bank, msg = TEXT_SPEED_MSG
        h.run_script(file=3, index=0, msg_bank=bank, program=E.message_script(bank, msg), settle=0)
        start, last, prev, changes = h.frame, None, None, 0
        for _ in range(TEXT_SPEED_FRAMES):
            h.step(1)
            digest = crop_digest(h.emu.screenshot(), TEXT_WINDOW)
            if prev is not None and digest != prev:
                last, changes = h.frame - start, changes + 1
            prev = digest
        shot = str(h.screenshot(f"textspeed_{mode}"))
        for _ in range(10):
            if h.get_var(E.SENTINEL_VAR) == 0x5A5A:
                break
            h.press("A", after=200)
        h.set_var(E.SENTINEL_VAR, saved)
        out[mode] = {"last_text_change_frame": last, "text_changes": changes, "screenshot": shot}
    return out


def observe_battle(h):
    """A scripted wild battle (Shuckle Lv5), FIGHT: the move buttons with their type icons."""
    import emu_harness as E
    E.wild_battle(h, 213, 5)
    if not h.wait_screen("battle_menu", 2400):
        return {"error": "the battle command menu never appeared"}
    h.touch(*E.BATTLE_BUTTONS["fight"], frames=10, after=90)
    shot, _ = screenshot(h, "battle_fight", crops=("type-icon-battle",))
    return {"fight": shot}


# --------------------------------------------------------------------------------------------- graphics screens
# (added 2026-10-09: one crop per graphics fix that had no scenario; the clock is pinned for these, see CLOCKS)
HM01, CHAIN_LOGGER, GROUDON, DROUGHT = 420, 744, 383, 70
HOLD = 30                           # frames a new crop must stay unchanged after its screenshot
HP_BOX_ANCHOR_X = 200             # battle: a column through the player HP box's HP bar frame
STATUS_POISON = 0x08                # party extension +0: u32 status (bit 3 = poison)
CARD_FLIP = (128, 100)              # trainer card: touching the card flips it
POKEATHLON_COURSE = 0               # var 0x8000 of the Pokeathlon Dome script (file 167): Speed Course
POKEATHLON_CMD = ("Pokeathlon", 0, 0, 0x8000, 0x800C, 0x8001, 0x8002, 0x8003)   # as file 167 calls it


def set_party_status(h, slot, status):
    """Live RAM edit: the status condition (party extension +0) of a party Pokemon, through the shared core.
    Battles and the summary read it from here."""
    h.edit_party_mon(slot, status=status)


def hp_box_top(h, x=HP_BOX_ANCHOR_X, rows=(100, 135), frames=60):
    """The player's HP box bobs (3 positions) while the command menu waits: step until it is at its highest
    position, so the crop is taken at the same phase on every ROM. The anchor is the first dark pixel of
    column x (the HP bar frame). Returns its y."""
    def anchor():
        img = h.emu.screenshot().convert("RGB")
        return next((y for y in range(*rows) if sum(img.getpixel((x, y))) < 200), None)
    seen = []
    for _ in range(frames):
        h.step(1)
        seen.append(anchor())
    top = min((y for y in seen if y is not None), default=None)
    for _ in range(frames):
        if anchor() == top:
            break
        h.step(1)
    return anchor()


def observe_bag(h):
    """HM01 first in the TM pocket and the Chain Logger first in Key Items (RAM edits); the bag on the TM pocket
    (HM label), then Key Items -> Chain Logger -> USE (the hack's logger screen and its bottom bar)."""
    import emu_harness as E
    h.bag_put_first(HM01, pocket="tm")
    h.bag_put_first(CHAIN_LOGGER, pocket="key")
    h.open_bag()
    h.bag_pocket("tm")
    h.step(60)
    tm, _ = screenshot(h, "bag_tm", crops=("bag-hm",), hold=HOLD)
    h.bag_pocket("key")
    h.touch(*E.BAG_SLOTS[0], frames=12, after=30)
    h.touch(*E.BAG_USE, frames=12, after=240)
    h.step(240)
    logger, _ = screenshot(h, "chain_logger", crops=("chain-logger-bar",), hold=HOLD)
    return {"tm": tm, "logger": logger}


def observe_dex(h):
    """Field menu -> POKeDEX (the list page with its header plate), A -> the entry of the selected Pokemon
    (full_bag_6mons.sav: Charmander, FIRE badge)."""
    import emu_harness as E
    h.touch(*E.FIELD_MENU["pokedex"], frames=12, after=300)
    h.step(60)
    lst, _ = screenshot(h, "dex_list", crops=("dex-header",), hold=HOLD)
    h.press("A", after=200)
    h.step(60)
    entry, _ = screenshot(h, "dex_entry", crops=("dex-type-badge",), hold=HOLD)
    return {"list": lst, "entry": entry}


def observe_card(h):
    """Field menu -> trainer card, touch the card to flip it: the back with the link battle W / L."""
    import emu_harness as E
    h.touch(*E.FIELD_MENU["card"], frames=12, after=300)
    h.step(60)
    front, _ = screenshot(h, "card_front")
    h.touch(*CARD_FLIP, frames=10, after=200)
    h.step(60)
    back, _ = screenshot(h, "card_back", crops=("trainer-card-back",), hold=HOLD)
    return {"front": front, "back": back}


def observe_pokegear(h):
    """Field menu -> POKeGEAR: the top screen's clock with the weekday (clock pinned: Friday 12:00)."""
    import emu_harness as E
    h.touch(*E.FIELD_MENU["pokegear"], frames=12, after=300)
    h.step(60)
    shot, _ = screenshot(h, "pokegear", crops=("pokegear-weekday",), hold=HOLD)
    return {"gear": shot}


def observe_save(h):
    """Field menu -> SAVE: the prompt's touch-screen YES / NO buttons; B answers no (nothing is saved)."""
    import emu_harness as E
    h.touch(*E.FIELD_MENU["save"], frames=12, after=300)
    h.step(30)
    shot, _ = screenshot(h, "save_prompt", crops=("yes-no",), hold=HOLD)
    h.press("B", after=120)
    return {"prompt": shot}


def observe_summary_status(h):
    """Party Pokemon 1 poisoned (RAM), party -> its summary: the status icon on the summary."""
    import emu_harness as E
    set_party_status(h, 0, STATUS_POISON)
    h.touch(*E.FIELD_MENU["pokemon"], frames=12, after=150)
    h.touch(*E.PARTY_SLOTS[0], frames=12, after=60)
    h.touch(*E.PARTY_SUMMARY, frames=12, after=150)
    h.step(60)
    shot, _ = screenshot(h, "summary_status", crops=("summary-status",), hold=HOLD)
    return {"summary": shot}


def observe_battle_status(h):
    """Lead poisoned (RAM), scripted wild battle against Groudon Lv5 (Drought: sun from the first turn): the
    command menu (PSN on the HP box, the SUN banner on FIGHT), then INFO (the panel's SWAP / EXIT hints)."""
    import emu_harness as E
    set_party_status(h, 0, STATUS_POISON)
    wild = E.wild_battle(h, GROUDON, 5)
    for a in wild["copies"]:        # Drought for certain (the hack's Groudon may roll another ability)
        h.write(int(a, 16), E.encode_pokemon(h.read(int(a, 16), 136), ability=DROUGHT))
    if not h.wait_screen("battle_menu", 2400):
        return {"error": "the battle command menu never appeared"}
    h.step(60)
    anchor = hp_box_top(h)
    # the HP box crop is phase-locked (no hold: the box moves again within a few frames); the banner's label is
    # held (its sun icon spins, outside the box)
    menu, _ = screenshot(h, "battle_status_menu", crops=("battle-status",))
    menu["hp_box_anchor_y"] = anchor
    banner, _ = screenshot(h, "battle_status_banner", crops=("weather-banner",), hold=HOLD)
    h.touch(*E.BATTLE_BUTTONS["info"], frames=12, after=150)
    h.step(60)
    info, _ = screenshot(h, "battle_status_info", crops=("battle-panel-labels",), hold=HOLD)
    return {"menu": menu, "banner": banner, "info": info}


def observe_pokeathlon(h):
    """The Pokeathlon Dome's own command (Speed Course, as script file 167 runs it): pick party Pokemon 1-3 on
    the team screen, YES, then A through the opening until the first event's instruction screen (Hurdle Dash),
    which waits for its START button."""
    import emu_harness as E
    h.run_script(program=E.script_bytes(("LockAll",), ("SetVar", 0x8000, POKEATHLON_COURSE), POKEATHLON_CMD,
                                        ("ReleaseAll",), ("End",)), settle=600)
    # team screen: A picks the Pokemon under the cursor, A drops it into the next free slot; the cursor then sits
    # on the box arrows (DOWN, RIGHT x n: back to the n-th icon of the row)
    keys = ["A", "A", "DOWN", "RIGHT", "RIGHT", "A", "A", "DOWN", "RIGHT", "RIGHT", "RIGHT", "A", "A", "A"]
    for k in keys:
        h.press(k, after=250)
    h.step(200)
    for _ in range(16):             # the announcer's lines; A does not touch the instruction screen's START
        h.press("A", after=400)
    h.step(60)
    shot, _ = screenshot(h, "pokeathlon_instructions", crops=("pokeathlon-label",), hold=HOLD)
    return {"instructions": shot}


# helpers of the fix scenarios, from the one-off recipes removed in 2e6fe55 (emu_guide0107.lead and
# .mon_details, emu_verify.MsgLog)
MSG_READERS = {0x0200BB0C: "18b581b0041c",    # ReadMsgDataIntoString(MsgData *, id, String *)
               0x0200BB40: "08b5031c1888",    # NewString_ReadMsgData(MsgData *, id)
               0x0200BB94: "18b581b0041c"}    # the same for a temporary MsgData (0x0200BBC8)


def lead(h, species, level=100, moves=None, pp=None):
    """Generator Pokemon made the party lead (old lead moves to its slot)."""
    mon = h.generate_pokemon(species, level=level)
    if moves:
        h.edit_party_mon(h.generated_slot, moves=moves, pp=pp)
    h.swap_party(0, h.generated_slot)
    return mon


def mon_details(raw):
    """Decrypted fields of a 236-byte party Pokemon (OT id, IVs, moves, held item, OT name, level), decoded
    by the shared save core."""
    import emu_harness as E
    return E.decode_party_pokemon(raw)


class MsgLog:
    """Every message string the game reads through the MsgData readers: rows (narc, bank, id, frame)
    (NewMsgDataFromNarc stores the NARC id at MsgData +4 and the file at +6)."""

    def __init__(self, h, limit=50000):
        self.h, self.rows, self.limit = h, [], limit
        h.check_code(MSG_READERS)

        def hook(h):
            if len(self.rows) < self.limit:
                md = h.reg.r0
                self.rows.append((h.u16(md + 4), h.u16(md + 6), h.reg.r1 & 0xFFFF, h.frame))
        for a in MSG_READERS:
            h.on_exec(a, hook)

    def close(self):
        for a in MSG_READERS:
            self.h.on_exec(a, None)


def observe_battle_error_marker(h):
    """Linoone against Camper Ward on Route 24, with the first Pokemon-name buffer of the battle forced to an
    invalid reference (r0 = 0 at the entry of the nickname helper BattleMsg_BufferMonName2): the characters
    the battle formatter's error path appends (String_AddChar called from ERROR_MARKER_PATHS), the battle_string
    ids read around them and a screenshot of the message window a little after the marker was written. The
    marker is the safety net for such references; the hack's known sources of them (Nature Power, the
    infatuation message) are fixed by battle-message-references, so the scenario makes one itself."""
    species, level, move = ERROR_MARKER_LEAD
    lead(h, species, level=level, moves=[move, 0, 0, 0], pp=[20, 0, 0, 0])
    ml = MsgLog(h)
    rows, shot = [], {}

    def add(m):
        lr = m.reg.lr & ~1
        if ERROR_MARKER_PATHS[0] <= lr < ERROR_MARKER_PATHS[1]:
            rows.append({"code": m.reg.r1 & 0xFFFF, "lr": lr, "frame": m.frame})

    def later(m):
        if rows and "path" not in shot and m.frame >= rows[0]["frame"] + 70:
            shot["path"] = str(m.screenshot("battle_error_marker"))
    forced = {"armed": False, "done": None}

    def invalid_ref(m):
        if forced["armed"] and forced["done"] is None:
            forced["done"] = {"was": m.reg.r0, "frame": m.frame}
            m.reg.r0 = 0
    h.on_exec(STRING_ADD_CHAR, add)
    h.on_exec(BUFFER_MON_NAME2, invalid_ref)
    h.on_frame(later)
    forced["armed"] = True
    h.trainer_battle(ERROR_MARKER_TRAINER)
    turns = []
    for _ in range(4):
        turns.append(h.battle_turn(0))
        if rows or turns[-1] != "menu":
            break
    h.on_exec(STRING_ADD_CHAR, None)
    first = [r for r in rows if rows and r["frame"] == rows[0]["frame"]]
    reads = [[b, i, fr] for narc, b, i, fr in ml.rows if narc == NARC_BATTLE_STRING]
    near = [x for x in reads if first and abs(x[2] - first[0]["frame"]) <= 5]
    return {"turns": turns, "marker_codes": [r["code"] for r in first], "marker_text": decode(
        struct.pack("<%dH" % len(first), *[r["code"] for r in first])) if first else "",
            "marker_sites": sorted({f"{r['lr']:#010x}" for r in first}), "marker_count": len(rows),
            "battle_strings_near": near, "screenshot": shot.get("path"), "forced": forced["done"]}


def observe_battle_references(h):
    """Two battles on Route 24. 1: Linoone (Nature Power only) against Camper Ward: which message prints after
    'used Nature Power' (bank 2 #120 'turned into', or bank 1 #120 'accuracy rose drastically'). 2: a wild
    Chansey (Attract only) against Tauros: the parameters of the per-turn infatuation message 1#452 (variant
    battler, {0}, {1}) and the references of the two Pokemon."""
    import emu_harness as E
    prints = []

    def bank1(m):
        prints.append({"bank": 1, "id": m.reg.r1, "params": [m.u32(m.reg.r2 + 4 * k) for k in range(4)],
                       "frame": m.frame})

    def bank2(m):
        prints.append({"bank": 2, "id": m.reg.r1, "params": [m.u32(m.reg.r2 + 4 * k) for k in range(3)],
                       "frame": m.frame})
    h.on_exec(PRINT_BANK1, bank1)
    h.on_exec(PRINT_BANK2, bank2)
    species, level, move = ERROR_MARKER_LEAD
    lead(h, species, level=level, moves=[move, 0, 0, 0], pp=[20, 0, 0, 0])
    h.trainer_battle(ERROR_MARKER_TRAINER)
    turns = []
    for _ in range(4):
        turns.append(h.battle_turn(0))
        if turns[-1] != "menu":
            break
    shot_np = str(h.screenshot("battle_references_np"))
    np_used = [k for k, p in enumerate(prints) if p["bank"] == 1 and p["id"] == 2179 and p["params"][2] == move]
    after = prints[np_used[0] + 1] if np_used and np_used[0] + 1 < len(prints) else None
    if turns and turns[-1] == "menu":            # the trainer battle is still on: run (forfeit is not offered)
        for _ in range(8):
            if h.battle_turn(0) == "field":
                break
    h.step(120)
    species, level, move = ATTRACT_LEAD
    lead(h, species, level=level, moves=[move, 0, 0, 0], pp=[40, 0, 0, 0])
    mark = len(prints)
    wild, wlevel, wmove = ATTRACT_WILD
    E.wild_battle(h, wild, wlevel, moves=[wmove])
    turns2 = []
    for _ in range(3):
        turns2.append(h.battle_turn(0))
        if turns2[-1] != "menu":
            break
    infat = [p for p in prints[mark:] if p["bank"] == 1 and p["id"] == INFATUATION_MSG]
    names = {p["params"][0] for p in prints[mark:] if p["bank"] == 1 and p["id"] == 2179}
    return {"turns": turns, "nature_power_next": after, "turns2": turns2, "infatuation": infat[:3],
            "used_battlers": sorted(names), "screenshot": shot_np,
            "screenshot_attract": str(h.screenshot("battle_references_attract"))}


def observe_safari(h):
    """The hack's random wild double forced (rand() % 4 == 0) on grass encounters from one saved state: a normal
    one on Route 1 and one in the Safari Zone (entered with the gate's commands, SAFARI_ENTER). Per case: the setup's
    type, the random-double flag, the wild Pokemon the game builds (WildLog), whether the battle's command menu
    lets RUN get back to the field. The hack builds a double setup for both, but the Safari path creates one
    wild Pokemon."""
    import emu_harness as E
    # The historical Lv9 lead can faint before the bounded escape checks on
    # a fresh candidate's higher-level encounter. Use a validated, fully
    # evolved native generator output; keep the original two-mon roster size.
    party = h.array(E.ARR_PARTY)
    count = h.u32(party + 4)
    generated = h.generate_pokemon(20, level=100)
    raw = h.read(party + 8 + 236 * generated["slot"], 236)
    if E.encode_pokemon(raw) != raw:
        raise ValueError("Safari fixture's native generator record changed")
    h.write(party + 8, raw)
    h.w32(party + 4, count)
    if h.read(party + 8, 236) != raw or not h.in_field():
        raise ValueError("Safari fixture replacement did not remain in field")
    base = Path(h.out) / "safari_base.dst"
    h.save_state(base)
    cur = {}

    def roll(h):
        cur["rolls"] = cur.get("rolls", 0) + 1
        h.reg.r0 = 0                                    # rand() % 4 == 0: the double is rolled

    def setup(h):
        sp = h.reg.sp
        bs = h.u32(sp + 0x2C)
        cur.setdefault("setups", []).append({"battle_type": h.u32(bs), "double_rolled": h.u32(sp + 0x10),
                                             "safari": h.u32(sp + 0x1C), "contest": h.u32(sp + 0x18)})
    h.on_exec(SAFARI_ROLL, roll)
    h.on_exec(SAFARI_SETUP_DONE, setup)
    log = E.WildLog(h)
    out = {}
    for case, enter, span in SAFARI_CASES:
        h.load_state(base)
        cur.clear()
        log.rows = []
        if enter:            # the Safari Zone gate's own commands (script file 119): start the game, warp in
            h.run_script(program=E.script_bytes(("LockAll",), *SAFARI_ENTER, ("ReleaseAll",), ("End",)), settle=60)
            h.warp(*SAFARI_GRASS_IN)
        row = {"position": list(h.position()), "safari_flag": h.get_flag(SAFARI_FLAG),
               "safari_balls": h.u16(h.array(E.ARR_LOCAL_FIELD) + SAFARI_BALLS_OFFSET),
               "field_screenshot": str(h.screenshot(f"safari_{case}_field"))}
        steps = 0
        while h.in_field() and not cur.get("setups") and steps < 240:
            for d in ("LEFT",) * span + ("RIGHT",) * span:
                if cur.get("setups"):
                    break
                h.walk(d, 1)
                steps += 1
        row.update(steps=steps, rolls=cur.get("rolls", 0), setups=cur.get("setups", []))
        if not cur.get("setups"):
            row["error"] = "no wild encounter"
            row["screenshot"] = str(h.screenshot(f"safari_{case}_noencounter"))
            out[case] = row
            continue
        h.step(900)
        row["battle_screenshot"] = str(h.screenshot(f"safari_{case}_battle"))
        row["wild"] = [{"species": r["species"], "pid": r["pid"], "checksum_ok": r["checksum_ok"]} for r in log.rows]
        row["fled"] = h.flee(max_tries=6, battle_menu_wait=60)
        row["after_screenshot"] = str(h.screenshot(f"safari_{case}_after"))
        out[case] = row
    return out


def _names(rom_path, bank_no):
    """Code units of every string of a027 bank <bank_no> in the ROM (type names 724, move names 739)."""
    import msgtool
    import ndspy.narc
    rom = msgtool.load_rom(rom_path)
    narc = ndspy.narc.NARC(msgtool.get_file(rom, "a/0/2/7"))
    return [[u for u in s if u != 0xFFFF] for s in msgtool.decrypt_bank(bytes(narc.files[bank_no]))[1]]


def _contains(units, part):
    n = len(part)
    return n > 0 and any(units[i:i + n] == part for i in range(len(units) - n + 1))


class TypeChangeLog:
    """battle_string bank 1 messages as the battle formatter builds them: the side's string id (ms_set_std, at
    the bl that loads it), the finished text (the word expander's end, r5 = the String) and every
    BufferTypeName call (slot, type, return address). The overlay 14 hooks check their code bytes first
    (other overlays use the same RAM outside battle)."""

    def __init__(self, h):
        self.h, self.rows, self.type_calls, self.pending = h, [], [], None
        h.on_exec(TC_SET_STRING, self._set_string)
        h.on_exec(TC_WORDS_END, self._words_end)
        h.on_exec(TC_TYPE_NAME, self._type_name)

    def _set_string(self, h):
        if h.read(TC_SET_STRING, 4) == TC_SET_STRING_CODE:
            self.pending = h.reg.r1 & 0xFFFF

    def _words_end(self, h):
        if self.pending is None or h.read(TC_WORDS_END, 4) != TC_WORDS_END_CODE:
            return
        s = h.reg.r5
        size = h.u16(s + 2)
        raw = h.read(s + 8, 2 * min(size, 512))
        self.rows.append({"id": self.pending, "frame": h.frame, "text": decode(raw), "units": codes(raw)})
        self.pending = None

    def _type_name(self, h):
        self.type_calls.append({"slot": h.reg.r1, "type": h.reg.r2, "lr": h.reg.lr & ~1, "frame": h.frame})

    def close(self):
        for a in (TC_SET_STRING, TC_WORDS_END, TC_TYPE_NAME):
            self.h.on_exec(a, None)


def page_sheet(pages, dest):
    """The battle message windows of the screenshots <pages> (paths) stacked into one image (from emu_open,
    removed in 2e6fe55)."""
    from PIL import Image
    crops = [Image.open(p).convert("RGB").crop((0, 140, 256, 192)) for p in pages]
    if not crops:
        return None
    sheet = Image.new("RGB", (256, 52 * len(crops)), (0, 0, 0))
    for i, c in enumerate(crops):
        sheet.paste(c, (0, 52 * i))
    sheet.save(dest)
    return str(dest)


def observe_typechange(h):
    """Scripted wild battles in which a Pokemon's type changes (TC_BATTLES): every battle_string bank 1
    message the formatter builds, the type-change ones (1212-1219) with their text, the BufferTypeName calls,
    and the code units of the new type's name and of the move's name, read from the ROM's a027 banks. One turn
    with the harness's battle_turn (B through the messages), then RUN."""
    import emu_harness as E
    types, moves = _names(h.rom, TC_TYPE_BANK), _names(h.rom, TC_MOVE_BANK)
    out = {}
    for name, (sp, lv, mv, ability, foe, flv, fmv, new_type, move) in TC_BATTLES.items():
        lead(h, sp, level=lv, moves=mv)
        h.edit_party_mon(0, item=0, **({"ability": ability} if ability else {}))
        log = TypeChangeLog(h)
        try:
            E.wild_battle(h, foe, flv, moves=fmv)
            if not h.wait_screen("battle_menu", 2400):
                out[name] = {"error": "the battle command menu never appeared"}
                continue
            pages = []
            result = h.battle_turn(0, shots=pages)
            sheet = page_sheet(pages, Path(h.out) / f"typechange_{name}.png")
            out[name] = {"turn": result, "messages": [r for r in log.rows if r["id"] in TC_IDS],
                         "type_name_calls": log.type_calls, "bank1_ids": [r["id"] for r in log.rows],
                         "new_type": new_type, "move": move, "type_units": types[new_type],
                         "move_units": moves[move], "sheet": sheet}
            if h.on_screen("battle_menu"):
                h.flee(max_tries=6, battle_menu_wait=0)
        finally:
            log.close()
    return out


def observe_cutecharm(h):
    """A scripted wild battle: Nidoqueen Lv100 with Cute Charm (ability written into the wild Pokemon) and only
    Splash; the lead Nidoking Lv50 has only Tackle (contact). CUTE_CHARM_TURNS turns of Tackle: the infatuation
    lines read (battle_string bank 1), the continuation the handler builds (after its call), the lead's
    infatuation entry after every turn, and how often the lead's Tackle ran."""
    import emu_harness as E
    lead(h, NIDOKING, level=50, moves=[TACKLE, 0, 0, 0], pp=[40, 0, 0, 0])
    ml = MsgLog(h)
    conts = []
    h.on_exec(CUTE_CHARM_CONT_OUT, lambda h: conts.append(h.read(h.reg.sp + 4, 8).hex()))
    info = E.wild_battle(h, NIDOQUEEN, 100, moves=[SPLASH], pp=[40])
    for a in E.pid_copies(h, info["pid"]):
        h.write(a, E.encode_pokemon(h.read(a, 136), ability=CUTE_CHARM))

    def records():
        out = {}
        tab = h.u32(BPP_TABLE)
        for pid in range(24):
            b = h.u32(tab + BPP_TABLE_OFF + 4 * pid)
            if 0x02000000 <= b < 0x02400000 and h.u16(b) in (NIDOKING, NIDOQUEEN):
                out[h.u16(b)] = {"id": pid, "ability": h.u16(b + BPP_ABILITY), "sex": h.u8(b + BPP_SEX),
                                 "love": h.read(b + BPP_LOVE, 8).hex()}
        return out
    turns = []
    for _ in range(CUTE_CHARM_TURNS):
        r = h.battle_turn(0)
        turns.append({"result": r, "records": records()})
        if r != "menu":
            break
    msgs = [i for narc, b, i, _ in ml.rows if narc == NARC_BATTLE_STRING and b == 1]
    shot, _ = screenshot(h, "cutecharm_end")
    return {"turns": turns, "conts": conts, "fell": sum(i in LOVE_FELL for i in msgs),
            "per_turn": sum(i in LOVE_TURN for i in msgs), "immobilised": sum(i in LOVE_IMMOBILE for i in msgs),
            "tackles": msgs.count(2179), "shot": shot}


def _status(h, mon):
    """Observe party status through the shared diagnostic codec, including native open records."""
    import emu_harness as E
    return E.decode_party_pokemon(h.read(mon, 236))["party"]["status"]


def _set_status(h, mon, value):
    import emu_harness as E
    h.write(mon, E.encode_pokemon(h.read(mon, 236), status=value))


def prepare_healbell_bench(h):
    """Replace disposable seed bench slots with validated native-generated records.

    Some historical seed slots are invalid. They are discarded as fixture input;
    swapping would incorrectly ask the strict codec to accept those old records.
    """
    import emu_harness as E
    prepared = []
    for slot in HEALBELL_BENCH:
        h.generate_pokemon(129, level=60)
        party = h.array(E.ARR_PARTY)
        source = party + 8 + 236 * h.generated_slot
        target = party + 8 + 236 * slot
        raw = h.read(source, 236)
        E.encode_pokemon(raw)  # strict validation; never repair native output
        if h.array(E.ARR_PARTY) != party or h.read(source, 236) != raw:
            raise RuntimeError("native Heal Bell fixture changed before copying")
        prepared.append((party, target, raw))
    # Generate everything first: subsequent native generator/menu frames can
    # temporarily open earlier party records. Install the buffered closed records
    # together, with no emulator steps between writes and status preparation.
    for party, target, raw in prepared:
        if h.array(E.ARR_PARTY) != party:
            raise RuntimeError("native Heal Bell party moved before copying")
        h.write(target, raw)
        if h.read(target, 236) != raw:
            raise RuntimeError("native Heal Bell fixture copy did not persist")
    return prepared


def install_healbell_entry_fixture(h, prepared):
    """Install validated disposable bench inputs before the native battle constructor."""
    import emu_harness as E
    if not h.in_field():
        raise RuntimeError("Heal Bell fixture installation outside the field")
    party = h.array(E.ARR_PARTY)
    expected = [party + 8 + 236 * slot for slot in HEALBELL_BENCH]
    if [target for owner, target, raw in prepared] != expected or any(owner != party for owner, target, raw in prepared):
        raise RuntimeError("Heal Bell fixture party/slot ownership mismatch")
    encoded = [(target, E.encode_pokemon(raw, status=HEALBELL_BENCH[slot]))
               for slot, (owner, target, raw) in zip(HEALBELL_BENCH, prepared)]
    if h.array(E.ARR_PARTY) != party:
        raise RuntimeError("Heal Bell fixture party changed before entry")
    for target, raw in encoded:
        h.write(target, raw)
        if h.read(target, 236) != raw:
            raise RuntimeError("Heal Bell entry fixture did not persist")
    return [hashlib.sha256(raw).hexdigest() for target, raw in encoded]


def observe_healbell(h):
    """A trainer battle: lead Chansey Lv60 with Heal Bell only, the bench poisoned / paralysed / burned (slots
    1-3); Heal Bell twice, then the POKeMON button: the status of
    each Pokemon the party screen draws (its copy, at the status-icon routine) and which loop built it."""
    import emu_harness as E
    lead(h, CHANSEY, level=60, moves=[HEAL_BELL, 0, 0, 0], pp=[5, 0, 0, 0])
    # The historical seed has inactive/uninitialized bench records. Build valid native
    # bench records instead of asking the strict codec to repair their checksums.
    prepared = prepare_healbell_bench(h)
    h.w32(h.array(E.ARR_PARTY) + 4, 4)
    party = h.array(E.ARR_PARTY) + 8
    for slot, value in HEALBELL_BENCH.items():
        _set_status(h, party + 236 * slot, value)
    before = [_status(h, party + 236 * i) for i in range(len(h.party()))]
    ml = MsgLog(h)
    entry = []
    def native_entry(m):
        if entry:
            raise RuntimeError("duplicate Heal Bell native script entry")
        entry.append(dict(frame=m.frame, records=install_healbell_entry_fixture(m, prepared)))
    # The saved bench is disposable input. Install its strict native-generated
    # replacements after LockAll, immediately before TrainerBattle constructs
    # any battle state; no battle records or outcomes are modified.
    h.on_exec(0x02048B64, native_entry)
    try:
        h.trainer_battle(HEALBELL_TRAINER)
    finally:
        h.on_exec(0x02048B64, None)
    if len(entry) != 1:
        raise RuntimeError("Heal Bell native entry fixture was not installed")
    turns = [h.battle_turn(0) for _ in range(2)]
    cures = [i for narc, b, i, _ in ml.rows if narc == NARC_BATTLE_STRING and b == 1 and i in HEALBELL_CURES]
    drawn, loops = [], []
    h.on_exec(STATUS_ICON, lambda h: drawn.append(_status(h, h.reg.r0)))
    for addr, name in HEALBELL_LIST_CALLS.items():
        h.on_exec(addr, (lambda n: lambda h: loops.append(n))(name))
    h.touch(*E.BATTLE_BUTTONS["pokemon"], frames=10, after=120)
    shot, _ = screenshot(h, "healbell_party")
    return {"before": before, "entry_fixture": entry, "turns": turns, "cure_messages": cures, "party_screen": drawn[:6],
            "loops": sorted(set(loops)), "shot": shot}


def observe_multihit(h):
    """Two scripted wild battles in which the first hit of Fury Cutter KOs: the wild Rattata (enemy side), then
    our Magikarp (player side). At the first call of Faint_Run (command 21) per battle: HpBarDone and the HP bars;
    for the enemy side also the bar's pixels every frame (a jump back up, the box leaving while not empty)."""
    import emu_harness as E
    out = {}
    for side, species, level, moves, wild, wlevel, wmoves in MULTIHIT_CASES:
        h.generate_pokemon(species, level=level)
        party = h.array(E.ARR_PARTY)
        h.write(party + 8, h.read(party + 8 + 236 * (h.u32(party + 4) - 1), 236))   # the new Pokemon leads
        h.edit_party_mon(0, **E.moveset(moves, [30] * len(moves)))
        faint = []

        def on_faint(h, faint=faint):
            if not faint:
                root = h.u32(HPBAR_ROOT)
                bars = [list(struct.unpack("<4i", h.read(root + HPBAR_ARRAY + HPBAR_SIZE * i, 16))) for i in range(4)]
                faint.append({"frame": h.frame, "hpbar_done": h.u8(HPBAR_DONE), "bars": bars})
        h.on_exec(FAINT_RUN, on_faint)
        E.write_rng(h, 1)
        E.wild_battle(h, wild, wlevel, moves=wmoves)
        if not h.wait_screen("battle_menu", 2400):
            return {"error": f"{side}: the battle command menu never appeared"}
        E.write_rng(h, 1)
        messages = MsgLog(h)
        h.touch(*E.BATTLE_BUTTONS["fight"], frames=10, after=40)
        h.touch(*E.MOVE_BUTTONS[0], frames=10, after=0)
        lx, x0, x1, y = ENEMY_HP_ROW
        pixels = []                     # (enemy HP box shown, coloured pixels of its bar) per frame
        for _ in range(900):
            h.step(1)
            img = h.emu.screenshot().convert("RGB")
            shown = max(img.getpixel((lx, y))) - min(img.getpixel((lx, y))) > 60      # the orange 'HP' label
            pixels.append((shown, sum(max(p) - min(p) > 60 for p in (img.getpixel((x, y)) for x in range(x0, x1)))))
            if faint and h.frame > faint[0]["frame"] + 90:          # the box has slid off by then
                break
        h.on_exec(FAINT_RUN, None)
        if not faint:
            return {"error": f"{side}: no faint (Faint_Run never ran)"}
        hit = [b for b in faint[0]["bars"] if b[2] > 0 and b[3] > 0]      # max hp and damage: the hit bar
        jumps = [(i, a[1], b[1]) for i, (a, b) in enumerate(zip(pixels, pixels[1:])) if a[0] and b[0]
                 and b[1] > a[1] + 3]
        left_full = [(i, a[1]) for i, (a, b) in enumerate(zip(pixels, pixels[1:])) if a[0] and not b[0] and a[1] > 0]
        out[side] = {"messages": [(n, b, i) for n, b, i, _ in messages.rows],
                     "rng_seed": 1, "faint": faint[0], "hit_bars": hit, "shot": h.screenshot(f"multihit_{side}"),
                     "pixel_jumps": jumps if side == "enemy" else None,
                     "box_left_with_fill": left_full if side == "enemy" else None}
        if side == "enemy":             # through the KO and Exp. messages back to the field
            for _ in range(40):
                if h.in_field():
                    break
                h.press("B", after=60)
            if not h.in_field():
                return dict(out, error="enemy: the battle did not end")
            h.step(60)
    return out


def closed_wild_fixture_copies(h, pid, scan):
    """Wait for the native finalizer to close every candidate record before editing."""
    import emu_harness as E
    for waited in range(61):
        copies = scan(h, pid)
        try:
            valid = bool(copies) and all(E.encode_pokemon(h.read(address, 136)) == h.read(address, 136) for address in copies)
        except ValueError:
            valid = False
        if valid:
            return copies
        if waited == 60:
            raise RuntimeError("native wild fixture records did not close; no record was edited")
        h.step(1)


def observe_battle_variant(h):
    """One wild battle per VARIANT_CASES row: the line's first print (variant battler, {0}, {1}) and a screenshot
    of the window after it; then the battle is left (run) when it goes on."""
    import emu_harness as E
    prints = []

    def bank1(m):
        prints.append({"id": m.reg.r1, "params": [m.u32(m.reg.r2 + 4 * k) for k in range(3)], "frame": m.frame})
    h.on_exec(VARIANT_PRINT_BANK1, bank1)
    out = {}
    for case, mine, wild, msg, max_turns in VARIANT_CASES:
        species, level, moves, item = mine
        h.generate_pokemon(species, level=level, item=item)
        h.edit_party_mon(h.generated_slot, moves=moves + [0] * (4 - len(moves)),
                         pp=[40] * len(moves) + [0] * (4 - len(moves)))
        h.swap_party(0, h.generated_slot)
        mark = len(prints)
        ws, wl, wm, wi = wild
        original_scan = E.pid_copies
        E.pid_copies = lambda m, pid: closed_wild_fixture_copies(m, pid, original_scan)
        try:
            E.wild_battle(h, ws, wl, item=wi, moves=wm)
        finally:
            E.pid_copies = original_scan
        turns = []
        for _ in range(max_turns):
            turns.append(h.battle_turn(0))
            if turns[-1] != "menu" or any(p["id"] == msg for p in prints[mark:]):
                break
        shot = str(h.screenshot(f"battle_variant_{case}"))
        if turns[-1] == "menu":
            if not h.flee(max_tries=6, battle_menu_wait=0):
                raise RuntimeError("battle-variant fixture did not return to the field")
            h.step(120)
        out[case] = {"turns": turns, "line": [p for p in prints[mark:] if p["id"] == msg][:2], "screenshot": shot}
    return out


def observe_pryce(h):
    """Pryce's Glacier Badge challenge (no Badge yet) once per PRYCE_CASES party, in one session: the party is
    edited in RAM (species, Ability, egg bit from slot 2; slots 0-1 stay), script 1 of file 928 is started, A answers the
    rule's pages and Yes. The battle is not fought: when msg 0 is shown, L801 TrainerBattle in the loaded copy
    of the script becomes 'SetVar SENTINEL, 0xB0B0; ReleaseAll; End', so reaching it ends the script. Verdict
    per case: 'battle' (L801 reached), 'refused' (msg 14 shown), None (neither within 40 presses)."""
    import emu_harness as E
    h.set_flag(PRYCE_HIDE_FLAG, False)
    stop = E.script_bytes(("SetVar", E.SENTINEL_VAR, 0xB0B0), ("ReleaseAll",), ("End",))
    party = h.array(E.ARR_PARTY)
    out = {}
    for name, (mons, _fixed, _original) in PRYCE_CASES.items():
        msgs = []

        def on_msg(m):
            ptr = m.u32(m.reg.r0 + 8)
            msgs.append(m.u8(ptr))
            if m.u8(ptr) == 0 and len(msgs) == 1:          # msg 0: the loaded file starts PRYCE_MSG0_ARG before
                m.write(ptr - PRYCE_MSG0_ARG + PRYCE_BATTLE, stop)
        h.w32(party + 4, 6)  # reactivate the six valid fixture records before editing later slots
        for slot, (sp, ab, egg) in enumerate(mons, start=2):
            h.edit_party_mon(slot, species=sp, ability=ab, egg=egg)
        h.w32(party + 4, 2 + len(mons))
        h.set_var(E.SENTINEL_VAR, 0)
        h.on_exec(NPC_MSG, on_msg)
        verdict = None
        try:
            h.run_script(file=PRYCE_SCRIPT[0], index=PRYCE_SCRIPT[1], msg_bank=PRYCE_SCRIPT[2], settle=40)
            for presses in range(1, 41):
                h.press("A", after=40)
                if h.get_var(E.SENTINEL_VAR) == 0xB0B0:
                    verdict = "battle"
                    break
                if PRYCE_REFUSED_MSG in msgs:
                    verdict = "refused"
                    break
            if verdict == "refused":
                for _ in range(8):                               # the rule's pages; B ends the message, and
                    h.press("B", after=40)                       # in the field it opens nothing
        finally:
            h.on_exec(NPC_MSG, None)
        decoded = [(m["species"], m["checksum_ok"]) for m in h.party()]
        out[name] = {"verdict": verdict, "messages": msgs, "presses": presses, "party": decoded}
        h.step(60)


def observe_faintcry(h):
    """Pokemon faint in five battles: a wild foe, the player's Pokemon, both at once (Explosion), a trainer's
    team and a double battle (Chuck, two foes to one Surf). Logged: every Faint_Run call (frame, battler,
    state), every cry the hack's cry routine plays (mode, species, pan, volume, heap, delay, form), every
    PlaySEWithPan and every sequence start."""
    import emu_battle_support as G
    import emu_harness as E
    runs, cries, sounds, starts = [], [], [], []

    def regs(h):
        r = h.reg
        return [r.r0, r.r1, r.r2, r.r3, h.u32(r.sp), h.u32(r.sp + 4), h.u32(r.sp + 8)]
    h.on_exec(FAINT_RUN, lambda h: runs.append((h.frame, h.reg.r1 & 0xFF, h.u8(FAINT_STATE))), exclusive=True)
    h.on_exec(CRY_PLAY, lambda h: cries.append([h.frame] + regs(h)), exclusive=True)
    h.on_exec(PLAYSE_PAN, lambda h: sounds.append((h.frame, h.reg.r0 & 0xFFFF, _s32(h.reg.r1))), exclusive=True)
    h.on_exec(FAINT_SEQ_START, lambda h: starts.append((h.frame, h.u32(h.reg.sp) & 0xFFFF)), exclusive=True)
    out = {}
    for case, (party, foe, _) in FAINT_CASES.items():
        marks = (len(runs), len(cries), len(sounds), len(starts))
        for slot, (species, level, moves, hp) in enumerate(party):
            if slot == 0:
                G.lead(h, species, level=level, **E.moveset(moves, [20] * len(moves)))
            else:
                h.generate_pokemon(species, level=level)
                h.edit_party_mon(h.generated_slot, **E.moveset(moves, [20] * len(moves)))
                h.swap_party(slot, h.generated_slot)
            if hp is not None:
                G.set_party_hp(h, slot, hp)
        if foe[0] == "wild":
            E.wild_battle(h, foe[1], foe[2], moves=foe[3], pp=[40] * len(foe[3]))
        else:
            h.run_script(program=E.script_bytes(("LockAll",), ("TrainerBattle", foe[1], foe[1] if foe[0] == "double"
                                                else 0, 0, 0), ("ReleaseAll",), ("End",)))
        if not h.wait_screen("battle_menu", 3000):
            return {"error": f"{case}: the battle command menu never appeared"}
        turns = []
        for _ in range(16):
            turn = _turn_targeted(h) if foe[0] == "double" else G.turn(h, 0)
            turns.append(turn)
            if turn != "menu":
                break
            if case == "player" and any(r[2] == 5 for r in runs[marks[0]:]):
                turns.append("fled" if h.flee(battle_menu_wait=0) else "flee failed")
                break
        h.run_until(lambda h: h.in_field(), 1200, every=10)
        h.step(240)
        out[case] = {"turns": turns, "in_field": h.in_field(), "screenshot": str(h.screenshot(f"faintcry_{case}")),
                     "faints": _faint_windows(runs[marks[0]:]),
                     "cries": [dict(zip(("frame", "mode", "species", "pan", "volume", "heap", "delay", "form"),
                                        [c[0], c[1], c[2], _s32(c[3])] + c[4:])) for c in cries[marks[1]:]],
                     "sounds": [{"frame": f, "seq": q, "pan": p} for f, q, p in sounds[marks[2]:]],
                     "starts": [{"frame": f, "seq": q} for f, q in starts[marks[3]:]]}
    return out


def _turn_targeted(h, max_frames=4000):
    """At the command menu: FIGHT, the first move and, in a double battle's target screen, the top-left button
    (the first move button's place); then B through the turn, our fainted Pokemon replaced from the party list
    (as emu_sweeps.b_turn). Returns 'menu', 'field' or 'stuck'."""
    import emu_battle_support as G
    import emu_harness as E
    h.touch(*E.BATTLE_BUTTONS["fight"], frames=10, after=90)
    h.touch(*E.MOVE_BUTTONS[0], frames=10, after=90)
    h.touch(*E.MOVE_BUTTONS[0], frames=10, after=0)     # the target screen (a spread move: any button)
    nxt = 2
    for i in range(0, max_frames, 4):
        h.step(4)
        if h.in_field():
            h.step(60)
            return "field"
        if i > 60 and h.on_screen("battle_menu"):
            return "menu"
        if i % 60 == 0 and G.match(h, G.PARTY_LIST):
            h.touch(*E.PARTY_SLOTS[nxt], frames=10, after=60)
            if G.match(h, G.PARTY_SUBMENU):
                h.touch(*G.SUBMENU_SHIFT, frames=10, after=30)
            nxt = nxt % 5 + 1
            continue
        if i % 64 == 60:
            h.press("B", after=0)
    return "stuck"


def _s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


def _faint_windows(runs):
    """Faint_Run calls -> one window per faint: from a call in state 0 after a call in another state (or the
    first call) to the last call before the next such start. Frames of the state changes as seen at entry."""
    out = []
    prev = None
    for frame, battler, state in runs:
        if state == 0 and (prev is None or prev != 0):
            out.append({"battler": battler, "start": frame, "end": frame, "states": [[state, frame]]})
        elif out:
            w = out[-1]
            w["end"] = frame
            if w["states"][-1][0] != state:
                w["states"].append([state, frame])
        prev = state
    return out


def observe_hitsound(h):
    """Pikachu Lv50 (Tackle, Thunderbolt) against three scripted wild Pokemon that only know Splash, one turn
    each, then RUN: every command-8 call (step 0) with its effectiveness class, and every sequence the game
    starts (number, frame, whether PlaySE's start succeeded)."""
    import emu_battle_support as G
    import emu_harness as E
    starts, actions = [], []          # starts: [frame, seq, PlaySE's result or None]

    def started(h):
        if starts and starts[-1][2] is None:
            starts[-1][2] = h.reg.r0
    h.on_exec(SEQ_START, lambda h: starts.append([h.frame, h.u32(h.reg.sp) & 0xFFFF, None]), exclusive=True)
    h.on_exec(PLAYSE_SEQ_RETURN, started, exclusive=True)
    h.on_exec(HIT_ACTION, lambda h: actions.append((h.frame, h.u32(h.reg.r2 + 4), h.u32(h.reg.r2 + 8)))
              if h.u32(h.reg.r1) == 0 else None, exclusive=True)
    species, level, moves = HIT_LEAD
    G.lead(h, species, level=level, **E.moveset(moves, [20] * len(moves)))
    out = {}
    for case, (slot, foe, foe_level, foe_moves, _) in HIT_FOES.items():
        a0, s0 = len(actions), len(starts)
        E.wild_battle(h, foe, foe_level, moves=foe_moves, pp=[40] * len(foe_moves))
        if not h.wait_screen("battle_menu", 2400):
            return {"error": f"{case}: the battle command menu never appeared"}
        turn = G.turn(h, slot)
        fled = h.flee(battle_menu_wait=0) if turn == "menu" else h.in_field()
        h.run_until(lambda h: h.in_field(), 900, every=10)
        h.step(240)                   # let the field settle before the next scripted battle
        shot = str(h.screenshot(f"hitsound_{case}_after"))
        out[case] = {"turn": turn, "fled": fled, "screenshot": shot,
                     "actions": [{"frame": f, "class": c, "move": m} for f, c, m in actions[a0:]],
                     "sounds": [{"frame": f, "seq": q, "started": r} for f, q, r in starts[s0:]]}
    return out


SCENARIOS = {
    # name: (save file or None for a blank battery, start map or None, observe, needs the Chinese reference run)
    "naming": ("full_bag_6mons.sav", None, observe_naming, True),
    "newgame": (None, None, observe_newgame, True),
    "pcbox": ("full_bag_6mons.sav", PC_MAP, observe_pcbox, False),
    "ivev": ("full_bag_6mons.sav", None, observe_ivev, True),
    "antipiracy": ("full_bag_6mons.sav", None, observe_antipiracy, False),
    "font": ("full_bag_6mons.sav", None, observe_font, False),
    "textspeed": ("full_bag_6mons.sav", None, observe_textspeed, False),
    "battle": ("full_bag_6mons.sav", None, observe_battle, True),
    "pryce": ("full_bag_6mons.sav", PRYCE_MAP, observe_pryce, False),
    "battle-variant": ("full_bag_6mons.sav", PC_MAP, observe_battle_variant, True),
    "multihit-ko": ("full_bag_6mons.sav", None, observe_multihit, False),
    "healbell": ("full_bag_6mons.sav", HEALBELL_MAP, observe_healbell, False),
    "cutecharm": ("full_bag_6mons.sav", None, observe_cutecharm, False),
    "bag": ("full_bag_6mons.sav", None, observe_bag, True),
    "dex": ("full_bag_6mons.sav", None, observe_dex, True),
    "card": ("full_bag_6mons.sav", None, observe_card, True),
    "pokegear": ("full_bag_6mons.sav", None, observe_pokegear, True),
    "save": ("full_bag_6mons.sav", None, observe_save, True),
    "summary-status": ("full_bag_6mons.sav", None, observe_summary_status, True),
    "battle-status": ("full_bag_6mons.sav", None, observe_battle_status, True),
    "pokeathlon": ("full_bag_6mons.sav", None, observe_pokeathlon, True),
    "battle-error-marker": ("full_bag_6mons.sav", ERROR_MARKER_MAP, observe_battle_error_marker, True),
    "battle-references": ("full_bag_6mons.sav", ERROR_MARKER_MAP, observe_battle_references, True),
    "evolution": ("full_bag_6mons.sav", None, observe_evolution, False),
    "safari": ("route1_path_2mons.sav", SAFARI_GRASS, observe_safari, False),
    "typechange": ("full_bag_6mons.sav", None, observe_typechange, False),
    "trade-evo": ("full_bag_6mons.sav", None, observe_trade_evo, False),
    "stone-use": ("full_bag_6mons.sav", None, observe_stone_use, False),
    "petilil-evo": ("full_bag_6mons.sav", None, observe_petilil_evo, False),
    "faintcry": ("full_bag_6mons.sav", None, observe_faintcry, False),
    "hitsound": ("full_bag_6mons.sav", None, observe_hitsound, False),
}
# scenarios that run with the clock pinned (weekday on the Pokegear, repeatable RNG); the older ones keep the host
# clock so that their approved crops stay as they were taken
PINNED_CLOCK = (2026, 10, 9, 12)    # Friday 12:00
CLOCKS = {sc: PINNED_CLOCK for sc in ("bag", "dex", "card", "pokegear", "save", "summary-status", "battle-status",
                                      "pokeathlon")}
CLOCKS["petilil-evo"] = PINNED_CLOCK    # outcome depends on the time of day (no crop: see CROP_CHECKS)
# safari: its outcome depends on the game's RNG; without the pinned clock the Safari case walked 240 steps without an
# encounter on some host times
CLOCKS["safari"] = PINNED_CLOCK
CLOCKS["healbell"] = PINNED_CLOCK
EXTERNAL = {"msgload", "texture-bounds", "reflection", "battle-heal"}  # scenarios run by other tools (memcheck.py,
#                                                         emu_texture_bounds.py, emu_reflection.py,
#                                                         emu_battle_heal.py)
ALL_SCENARIOS = tuple(SCENARIOS) + tuple(sorted(EXTERNAL))


def observe(scenario, rom, sav_dir, out):
    """Run one in-process scenario (in a child process: one emulator per process)."""
    import emu_harness as E
    sav, start, fn, _ = SCENARIOS[scenario]
    # the emulator runs in a private working directory: every path absolute
    rom, sav_dir, out = Path(rom).resolve(), Path(sav_dir).resolve(), Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    if sav is None:
        with E.Harness(rom, out=out, verbose=False) as h:
            obs = fn(h)
    else:
        hooks = antipiracy_hooks if scenario == "antipiracy" else None
        place = start or (None, None, None)
        import datetime
        clock = datetime.datetime(*CLOCKS[scenario]) if scenario in CLOCKS else None
        with E.start_at(*place, rom=rom, sav=Path(sav_dir) / sav, out=out, verbose=False, hooks=hooks,
                        clock=clock) as h:
            obs = fn(h)
    obs["seconds"] = round(time.time() - t0, 1)
    return obs


# --------------------------------------------------------------------------------------------- classifiers
def _state(fixed_ok, original_ok, why):
    return ("fixed" if fixed_ok and not original_ok else "original" if original_ok and not fixed_ok
            else "unclear"), why


def judge_namelen(scenario, obs, ref=None):
    sites = obs.get("max_len", {})
    want = {"naming": ("namelen-player-script", "namelen-rival-script", "namelen-nickname-script"),
            "newgame": ("namelen-player-intro", "namelen-rival-intro")}[scenario]
    got = {s: sites.get(s) for s in want}
    fixed = all(got[s] == [NAMING_SITES_BY_ID[s][1]] for s in want)
    original = all(got[s] == [NAMING_SITES_BY_ID[s][2]] for s in want)
    why = {"max_len": got}
    if scenario == "naming":
        player, nick = obs["player"], obs["nickname"]
        typed = (len(player["codes"]), len(nick["codes"]))
        why["typed_lengths"] = {"player": typed[0], "nickname": typed[1], "player_text": player["text"],
                                "nickname_text": nick["text"]}
        # the typed names: 7 / 10 with the fix, 5 / 5 without (A on the first key types 'A' either way)
        fixed = fixed and typed == (7, 10)
        original = original and typed == (5, 5)
    return _state(fixed, original, why)


def judge_naming_keyboard(scenario, obs, ref=None):
    player = obs["player"]
    first = player["codes"][:1]
    why = {"ime_path_runs": obs["ime_path_runs"], "first_code": [f"{c:#06x}" for c in first],
           "player_text": player["text"]}
    fixed = obs["ime_path_runs"] == 0 and first == [CH_A] and set(player["codes"]) == {CH_A}
    # without the fix the first key is a blank pinyin candidate: nothing is typed (the name may be a default)
    original = obs["ime_path_runs"] > 0 and set(player["codes"]) != {CH_A}
    return _state(fixed, original, why)


def _judge_crop(key, shot, ref_shot):
    """'fixed': the crop is the approved one (APPROVED) and not the Chinese ROM's; 'original': it is the
    Chinese ROM's. Any other picture (a mirrored label, a wrong palette, a missing tile) is 'unclear'. A crop
    still waiting for the user's approval (PENDING) is 'pending' when it differs from the Chinese ROM's; the run
    passes with it, and the report lists it as pending approval. A crop that changed during its hold
    (animation) is 'unclear'."""
    mine = (shot or {}).get("crops", {}).get(key)
    theirs = (ref_shot or {}).get("crops", {}).get(key)
    approved = APPROVED.get(key) or {}
    why = {"crop": CROPS[key], "digest": mine, "chinese_rom_digest": theirs, "approved_digest": approved.get("digest"),
           "approved_by": approved.get("approved_by"), "pending_approval": key in PENDING}
    if not mine or not theirs:
        return "unclear", dict(why, error="crop missing")
    if key in (shot or {}).get("unstable", []) or key in (ref_shot or {}).get("unstable", []):
        return "unclear", dict(why, error=f"{key} changed during its hold (an animation in the box)")
    if key in PENDING:
        return ("pending" if mine != theirs else "original"), why
    if not approved.get("digest"):
        return "unclear", dict(why, error=f"no approved digest for {key}")
    return _state(mine == approved["digest"] and mine != theirs, mine == theirs, why)


# (scenario, fix) -> (crop, the observation key of the screenshot that holds it): the crop judges
CROP_CHECKS = {
    ("naming", "gfx-naming-tabs"): ("naming-tabs", "player"),
    ("newgame", "gfx-title-subtitle"): ("title-subtitle", "title"),
    ("ivev", "gfx-type-icons"): ("type-icon-summary", "skills"),
    ("battle", "gfx-type-icons"): ("type-icon-battle", "fight"),
    ("bag", "gfx-bag-labels"): ("bag-hm", "tm"),
    ("bag", "gfx-linkcapture-bar"): ("chain-logger-bar", "logger"),
    ("dex", "gfx-dex-header"): ("dex-header", "list"),
    ("dex", "gfx-dex-type-badges"): ("dex-type-badge", "entry"),
    ("card", "gfx-trainer-card"): ("trainer-card-back", "back"),
    ("pokegear", "gfx-pokegear-calendar"): ("pokegear-weekday", "gear"),
    ("save", "gfx-yes-no-buttons"): ("yes-no", "prompt"),
    ("summary-status", "gfx-summary-labels"): ("summary-status", "summary"),
    ("battle-status", "gfx-battle-status-icons"): ("battle-status", "menu"),
    ("battle-status", "gfx-weather-banners"): ("weather-banner", "banner"),
    ("battle-status", "gfx-battle-panel-labels"): ("battle-panel-labels", "info"),
    ("pokeathlon", "gfx-pokeathlon"): ("pokeathlon-label", "instructions"),
}


def crop_judge(key, shot_key):
    return lambda s, o, r: _judge_crop(key, o.get(shot_key), (r or {}).get(shot_key))


def judge_outfit(scenario, obs, ref=None):
    items = obs.get("items")
    if not items:
        return "unclear", {"error": obs.get("error", "no list items")}
    texts = [i["text"] for i in items]
    read = obs.get("read_by_the_game", [])
    why = {"items": texts, "read_by_the_game": read}
    english = ["Outfit 1", "Outfit 2", "Outfit 3", "OK"]
    fixed = texts == english and read == english
    original = all(i["in_original_slots"] for i in items) and not any(t in english for t in texts)
    return _state(fixed, original, why)


def judge_pcbox(scenario, obs, ref=None):
    """The window templates in RAM (width and every moved base tile) and the name's pixels: with the fix the
    name's last letter reaches into the 8th tile (x 120-127); without it the text stops at x 119."""
    why = {k: obs.get(k) for k in ("name_window_width", "base_tiles", "ink_columns_x120_127", "name_ink_pixels",
                                   "name_ink_right", "template")}
    right = obs.get("name_ink_right")
    fixed = (obs["name_window_width"] == 8 and obs.get("base_tiles") == PCBOX_BASES["fixed"]
             and obs["ink_columns_x120_127"] > 0 and right is not None and right >= 120)
    original = (obs["name_window_width"] == 7 and obs.get("base_tiles") == PCBOX_BASES["original"]
                and obs["ink_columns_x120_127"] == 0 and right is not None and right <= 119)
    return _state(fixed, original, why)


def pair_pcbox(fixed, control):
    """The fixed name shows more of the text than the cut one."""
    return fixed["name_ink_pixels"] > control["name_ink_pixels"], {
        "name_ink_pixels": [fixed["name_ink_pixels"], control["name_ink_pixels"]]}


def judge_ivev(scenario, obs, ref=None):
    dist = obs["iv_ev_distance"]
    why = {k: obs[k] for k in ("iv_x", "header_x", "iv_calls", "iv_ev_distance")}

    def is_state(iv, header):
        # the right edges of the IV and EV numbers are (EV x - IV x) apart; the last digits' ink moves the
        # measured edge by 1 px (observed 31-33 with the fix, 37-39 without)
        return (obs["iv_x"] == [iv] and obs["header_x"] == [header] and obs["iv_calls"] >= 6
                and all(d is not None and abs(d - (IVEV_EV_X - iv)) <= 1 for d in dist))
    return _state(is_state(0x20, 0x28), is_state(0x1A, 0x22), why)


def pair_ivev(fixed, control):
    """Row by row the IV column sits exactly 6 px further right (the same digits on both builds)."""
    shift = [c - f if c is not None and f is not None else None
             for f, c in zip(fixed["iv_ev_distance"], control["iv_ev_distance"])]
    return shift == [0x20 - 0x1A] * len(IVEV_ROWS), {"iv_shift_px": shift}


def judge_antipiracy(scenario, obs, ref=None):
    entries = obs["entries"]
    why = {"entries": entries}
    reached = set(entries) == {f"{e:#010x}" for e in ANTIPIRACY_ENTRIES}
    genuine = all(entries[f"{e:#010x}"]["returns"] == [v] for e, v in ANTIPIRACY_ENTRIES.items()
                  if f"{e:#010x}" in entries)
    stubs = all(e["body_runs"] == 0 and all(c != ANTIPIRACY_PROLOGUE.hex() for c in e["code"])
                for e in entries.values())
    bodies = all(e["body_runs"] == e["calls"] > 0 for e in entries.values())
    # DeSmuME passes the checks either way, so both return the genuine values; the fix skips the check bodies
    return _state(reached and genuine and stubs, reached and genuine and bodies, why)


def judge_font(scenario, obs, ref=None):
    fonts = obs["fonts"]
    why = {"fonts": fonts}

    def is_state(state):
        return all(fonts[str(fi)]["widths"] == [[FONT_WIDTHS[state][fi]] * len(FONT_CODES)] for fi in FONT_RAM)
    return _state(is_state("fixed"), is_state("original"), why)


def judge_textspeed(scenario, obs, ref=None):
    n, f = obs["normal"]["last_text_change_frame"], obs["fast"]["last_text_change_frame"]
    why = {"normal_page_frames": n, "fast_page_frames": f, "message": "%d#%d" % TEXT_SPEED_MSG}
    if not n or not f:
        return "unclear", dict(why, error="no text printed")
    why["normal_over_fast"] = round(n / f, 2)
    # FAST prints up to three glyphs per frame (D-1601): its page completes in well under half NORMAL's frames;
    # the hack has no FAST and ignores the bits (observed: 28 / 8 frames with the fix, 29 / 30 without)
    return _state(n / f >= 2.0, n / f <= 1.25, why)


def judge_battle_error_marker(scenario, obs, ref=None):
    """'fixed': the marker appended is "(Error) "; 'original': it is the hack's ( 错 误 ). The Chinese reference run
    must show the original marker (the path is reached the same way there), else nothing is proven."""
    got = tuple(obs.get("marker_codes") or ())
    why = {"marker_text": obs.get("marker_text"), "marker_codes": [f"{c:#06x}" for c in got],
           "sites": obs.get("marker_sites"), "battle_strings_near": obs.get("battle_strings_near"),
           "turns": obs.get("turns"), "screenshot": obs.get("screenshot")}
    if ref is not None:
        ref_codes = tuple(ref.get("marker_codes") or ())
        why["reference_codes"] = [f"{c:#06x}" for c in ref_codes]
        if ref_codes != ERROR_MARKER["original"]:
            return "unclear", dict(why, error="the Chinese ROM did not print its marker on this path")
    return _state(got == ERROR_MARKER["fixed"], got == ERROR_MARKER["original"], why)


def judge_battle_references(scenario, obs, ref=None):
    """'fixed': Nature Power is followed by bank 2 #120 ('turned into', the move as its only parameter) and the
    infatuation message names the infatuated Pokemon ({0} = the variant battler) and the attracter ({1}: another
    valid reference). 'original': bank 1 #120 follows Nature Power with a parameter that is no Pokemon reference
    (> 25), and the infatuation message's {0} is 0. The Chinese reference run must show the original."""
    def state(o):
        nxt, inf = o.get("nature_power_next") or {}, o.get("infatuation") or []
        np_fixed = nxt.get("bank") == 2 and nxt.get("id") == 120
        np_orig = nxt.get("bank") == 1 and nxt.get("id") == 120 and not 1 <= nxt.get("params", [0, 0])[1] <= 25
        inf_fixed = bool(inf) and all(p["params"][1] == p["params"][0] and 1 <= p["params"][2] <= 25
                                      and p["params"][2] != p["params"][0] for p in inf)
        inf_orig = bool(inf) and all(p["params"][1] == 0 for p in inf)
        return np_fixed and inf_fixed, np_orig and inf_orig
    fixed, original = state(obs)
    why = {"nature_power_next": obs.get("nature_power_next"), "infatuation": obs.get("infatuation"),
           "turns": [obs.get("turns"), obs.get("turns2")], "screenshots": [obs.get("screenshot"),
                                                                           obs.get("screenshot_attract")]}
    if ref is not None and state(ref) != (False, True):
        return "unclear", dict(why, error="the Chinese ROM did not show the original behaviour")
    return _state(fixed, original, why)


def judge_safari(scenario, obs, ref=None):
    """Both builds: the forced roll gives the Route 1 encounter the double setup and two wild Pokemon (the hack's
    random doubles are untouched). Safari Zone: 'original' = the double setup with one wild Pokemon (the freeze);
    'fixed' = the double was rolled but the Safari setup was built, one wild Pokemon, and RUN reached the field."""
    wild, saf = obs.get("wild", {}), obs.get("safari", {})

    def one(row):
        st = row.get("setups") or [{}]
        return st[-1], len(row.get("wild", []))
    ws, wn = one(wild)
    ss, sn = one(saf)
    why = {"wild": {"battle_type": ws.get("battle_type"), "double_rolled": ws.get("double_rolled"), "wild_mons": wn,
                    "fled": wild.get("fled")},
           "safari": {"battle_type": ss.get("battle_type"), "double_rolled": ss.get("double_rolled"),
                      "safari_flag": ss.get("safari"), "wild_mons": sn, "fled": saf.get("fled"),
                      "error": saf.get("error")}}
    doubles_kept = (ws.get("battle_type") == BATTLE_DOUBLE_WILD and ws.get("double_rolled") == 1 and wn == 2
                    and not ws.get("safari"))
    in_safari = bool(ss.get("safari")) and ss.get("double_rolled") == 1 and sn == 1
    fixed = doubles_kept and in_safari and ss.get("battle_type") == BATTLE_SAFARI and saf.get("fled") is True
    original = doubles_kept and in_safari and ss.get("battle_type") == BATTLE_DOUBLE_WILD
    return _state(fixed, original, why)


def judge_typechange(scenario, obs, ref=None):
    """Per battle: the type-change message's text holds the new type's name and not the move's, with a
    BufferTypeName call from the expander's type case for the new type (fixed); or it holds the move's name
    and BufferTypeName is never called from the expander (original, the hack: the slot keeps the move)."""
    why, fixed, original = {}, [], []
    for name in TC_BATTLES:
        b = obs.get(name) or {}
        msgs = b.get("messages") or []
        calls = [c for c in b.get("type_name_calls", []) if c.get("lr") == TC_TYPE_CASE_RETURN]
        if not msgs:
            why[name] = {"error": b.get("error") or "no type-change message", "bank1_ids": b.get("bank1_ids")}
            fixed.append(False)
            original.append(False)
            continue
        units, t, m = msgs[-1]["units"], b["type_units"], b["move_units"]
        has_type, has_move = _contains(units, t), _contains(units, m)
        why[name] = {"id": msgs[-1]["id"], "text": msgs[-1]["text"], "type_name": has_type, "move_name": has_move,
                     "type_case_calls": [c["type"] for c in calls]}
        fixed.append(has_type and not has_move and [c["type"] for c in calls] == [b["new_type"]])
        original.append(has_move and not calls)
    return _state(all(fixed), all(original), why)


def judge_cutecharm(scenario, obs, ref=None):
    turns = obs.get("turns") or []
    last = (turns[-1]["records"] if turns else {})
    lead, holder = (last.get(str(sp), last.get(sp)) for sp in (NIDOKING, NIDOQUEEN))   # JSON keys are strings
    why = {k: obs.get(k) for k in ("fell", "per_turn", "immobilised", "tackles", "conts")}
    why["turns"] = [t["result"] for t in turns]
    if not lead or not holder or holder["ability"] != CUTE_CHARM or (lead["sex"], holder["sex"]) != (0, 1):
        return "unclear", dict(why, error="no battle with a male attacker and a female Cute Charm holder",
                               records=last)
    love = bytes.fromhex(lead["love"])
    kind, linked = love[4] & 7, (love[4] | love[5] << 8) >> 3 & 0x3F
    why.update(lead_love=lead["love"], kind=kind, linked_to=linked, holder_id=holder["id"])
    # the hack: 'fell in love!' (once per successful 50 % roll), an empty entry (kind 0), no per-turn line;
    # the fix: 'fell in love!' once, the entry linked to the holder (kind 3), the per-turn line every turn after
    fixed = obs.get("fell") == 1 and kind == 3 and linked == holder["id"] and (obs.get("per_turn") or 0) >= 1
    original = (obs.get("fell") or 0) >= 1 and kind == 0 and not obs.get("per_turn")
    return _state(fixed, original, why)


def judge_healbell(scenario, obs, ref=None):
    shown = obs.get("party_screen", [])
    bench = [shown[s] for s in sorted(HEALBELL_BENCH)] if len(shown) >= 4 else None
    why = {"cure_messages": obs.get("cure_messages"), "party_screen_status": [hex(x) for x in shown],
           "loops": obs.get("loops"), "turns": obs.get("turns")}
    # both builds cure (the battle prints all three cure messages) and build the screen in the POKeMON loop;
    # the fix shows the cured bench, the hack the statuses from before the battle
    ok = sorted(obs.get("cure_messages") or []) == sorted(HEALBELL_CURES) and obs.get("loops") == ["pokemon"]
    return _state(ok and bench == [0, 0, 0], ok and bench == [HEALBELL_BENCH[s] for s in sorted(HEALBELL_BENCH)],
                  why)


def judge_battle_variant(scenario, obs, ref=None):
    """'fixed': in every case the line's variant battler is the Pokemon it names ({0}). 'original': in every case
    it is another Pokemon (the attacker, the move user or the Destiny Knot holder). A case whose line never
    printed makes the run 'unclear'. The Chinese reference run must show the original."""
    def state(o):
        rows = [(o.get(c[0]) or {}).get("line") or [] for c in VARIANT_CASES]
        if not all(rows):
            return False, False
        same = [all(p["params"][0] == p["params"][1] for p in r) for r in rows]
        other = [all(p["params"][0] != p["params"][1] for p in r) for r in rows]
        return all(same), all(other)
    fixed, original = state(obs)
    why = {c[0]: [p["params"] for p in (obs.get(c[0]) or {}).get("line") or []] for c in VARIANT_CASES}
    if ref is not None and state(ref) != (False, True):
        return "unclear", dict(why, error="the Chinese ROM did not show the original behaviour")
    return _state(fixed, original, why)


def judge_pryce(scenario, obs, ref=None):
    """Every PRYCE_CASES party gets the verdict of the fix (only a weather-changing Ability is refused) or of
    the hack (the 28 species are refused, whatever their Ability)."""
    why = {name: (obs.get(name) or {}).get("verdict") for name in PRYCE_CASES}
    if obs.get("error"):
        return "unclear", dict(why, error=obs["error"])
    fixed = all(why[n] == f for n, (_m, f, _o) in PRYCE_CASES.items())
    original = all(why[n] == o for n, (_m, _f, o) in PRYCE_CASES.items())
    return _state(fixed, original, why)


def judge_faintcry(scenario, obs, ref=None):
    """Both verdicts require complete faint-state paths and successful return to the field. fixed: each faint
    plays one faint-mode cry (mode 5, volume 127, heap 5, no delay; species as expected), with a SEQ_PV start,
    followed by one SEQ_SE_DP_POKE_DEAD3 (1795) start with the same pan, +117 for a foe and -117 for the player.
    This observes sequence-start ordering, not actual cry-end timing or audible output.
    original: the same completed faints, no faint-mode cry and no 1795 at all."""
    if obs.get("error"):
        return "unclear", {"error": obs["error"]}
    why, fixed_ok, original_ok = {}, True, True
    for case, (_, _, want) in FAINT_CASES.items():
        c = obs.get(case) or {}
        turns = c.get("turns") or []
        terminal = ("field", "fled") if case == "player" else ("field",)
        if c.get("in_field") is not True or not turns or turns[-1] not in terminal \
                or any(t != "menu" for t in turns[:-1]):
            return "unclear", dict(why, error=f"{case}: battle did not finish successfully",
                                   turns=turns, in_field=c.get("in_field"))
        wins = c.get("faints") or []
        cries = [x for x in c.get("cries", []) if x["mode"] == FAINT_CRY_MODE]
        dead = [x for x in c.get("sounds", []) if x["seq"] == SEQ_POKE_DEAD3]
        if len(wins) < len(want) or (want[0][1] is not None and len(wins) != len(want)):
            return "unclear", dict(why, error=f"{case}: {len(wins)} faints, expected {len(want)}"
                                   f"{' or more' if want[0][1] is None else ''}")
        seen = []
        for w in wins:
            states = [s[0] for s in w.get("states", [])]
            # Entry hooks see state 3 only on the unraised path: state 2 falls through
            # to state 3 and advances to 4 in the same call. State 5 waits for the
            # health box; reaching it alone is insufficient without field return above.
            if states not in ([0, 1, 3, 4, 5], [0, 1, 2, 4, 5]):
                return "unclear", dict(why, error=f"{case}: incomplete or invalid faint-state path",
                                       battler=w.get("battler"), states=states)
            cw = [x for x in cries if w["start"] <= x["frame"] <= w["end"]]
            dw = [x for x in dead if w["start"] <= x["frame"] <= w["end"]]
            one = len(cw) == 1 and len(dw) == 1
            ok = one and cw[0]["frame"] < dw[0]["frame"] and cw[0]["pan"] == dw[0]["pan"] \
                and abs(cw[0]["pan"]) == FAINT_PAN and (cw[0]["volume"], cw[0]["heap"], cw[0]["delay"]) == (127, 5, 0) \
                and any(s["frame"] == cw[0]["frame"] and s["seq"] == SEQ_PV for s in c.get("starts", [])) \
                and any(s["frame"] == dw[0]["frame"] and s["seq"] == SEQ_POKE_DEAD3 for s in c.get("starts", []))
            side = None if not cw else "foe" if cw[0]["pan"] > 0 else "player"
            seen.append((side, cw[0]["species"] if cw else None))
            fixed_ok = fixed_ok and ok
        if want[0][1] is not None:
            fixed_ok = fixed_ok and sorted(seen, key=str) == sorted(want, key=str)
        else:       # a team: at least the expected foe faints; our Pokemon may faint too (double battle)
            fixed_ok = fixed_ok and sum(s == "foe" for s, _ in seen) >= len(want) and None not in [s for s, _ in seen]
        original_ok = original_ok and not cries and not dead
        why[case] = {"faints": len(wins), "faint_cries": [(x["species"], x["pan"]) for x in cries],
                     "faint_sounds": [x["pan"] for x in dead], "expected": want, "turns": c.get("turns")}
    return _state(fixed_ok, original_ok, why)


def judge_hitsound(scenario, obs, ref=None):
    """fixed: in every case each damage action has the expected class and its hit sound starts (PlaySE's start
    returns 1) in the same frame; original: damage actions of every class and no hit sound (1788-1790) at all."""
    if obs.get("error"):
        return "unclear", {"error": obs["error"]}
    why, fixed_ok, any_hit = {}, True, False
    for case, (_, _, _, _, want) in HIT_FOES.items():
        c = obs.get(case) or {}
        acts = c.get("actions") or []
        hits = [s for s in c.get("sounds", []) if s["seq"] in HIT_SOUNDS.values()]
        any_hit = any_hit or bool(hits)
        mine = [a for a in acts if a["class"] == want]
        heard = [a for a in mine if any(s["frame"] == a["frame"] and s["seq"] == HIT_SOUNDS[want]
                                        and s.get("started") == 1 for s in hits)]
        why[case] = {"classes": [a["class"] for a in acts], "hit_sounds": [s["seq"] for s in hits],
                     "expected": HIT_SOUNDS[want], "with_sound": len(heard), "of": len(mine)}
        if not mine:
            return "unclear", dict(why, error=f"{case}: no damage action with class {want}")
        fixed_ok = fixed_ok and len(heard) == len(acts) == len(mine)
    return _state(fixed_ok, not any_hit, why)


NAMING_SITES_BY_ID = {v[0]: v for v in NAMING_SITES.values()}
JUDGES = {
    ("naming", "namelen"): judge_namelen,
    ("newgame", "namelen"): judge_namelen,
    ("naming", "naming-keyboard"): judge_naming_keyboard,
    ("newgame", "outfit-chooser-strings"): judge_outfit,
    ("pcbox", "pcbox-name-width"): judge_pcbox,
    ("ivev", "ivev-panel"): judge_ivev,
    ("antipiracy", "antipiracy"): judge_antipiracy,
    ("font", "font-glyphs"): judge_font,
    ("textspeed", "text-speed"): judge_textspeed,
    ("battle-error-marker", "battle-message-error-marker"): judge_battle_error_marker,
    ("battle-references", "battle-message-references"): judge_battle_references,
    ("safari", "safari-no-wild-double"): judge_safari,
    ("typechange", "type-change-message"): judge_typechange,
    ("cutecharm", "cute-charm-infatuation"): judge_cutecharm,
    ("healbell", "battle-party-status-sync"): judge_healbell,
    ("battle-variant", "battle-message-variant"): judge_battle_variant,
    ("pryce", "pryce-weather-rule"): judge_pryce,
    ("faintcry", "battle-faint-cry"): judge_faintcry,
    ("hitsound", "battle-hit-sound"): judge_hitsound,
}


# --------------------------------------------------------------------------------------------- external scenarios
def run_msgload(rom, cn, sav_dir, out):
    """memcheck.py's 'summary' scenario (party -> summary, switch Pokemon on every page; the rc3 crash)."""
    out = Path(out)
    t0 = time.time()
    r = subprocess.run([sys.executable, str(TOOLS / "memcheck.py"), "run", "--saves", str(sav_dir), "--rom", str(rom),
                        "--ref", str(cn), "--scenario", "summary", "--out", str(out), "--json",
                        str(out / "memcheck.json")], capture_output=True, text=True)
    try:
        rep = json.loads((out / "memcheck.json").read_text())
    except (OSError, ValueError):
        return {"error": f"memcheck.py failed (rc {r.returncode}): {r.stderr[-800:]}", "seconds": 0}
    sc = rep.get("scenarios", {}).get("summary", {})
    return {"rc": r.returncode, "status": sc.get("status"), "findings": sc.get("findings", []),
            "report": str(out / "memcheck.json"), "seconds": round(time.time() - t0, 1)}


def judge_msgload(scenario, obs, ref=None):
    sig = [f.get("signature") for f in obs.get("findings", []) if f.get("category") == "english_regression"]
    why = {"status": obs.get("status"), "english_regressions": sig, "report": obs.get("report")}
    crash = any(s and s[0] == "allocation" and s[1] == 19 for s in sig)
    return _state(obs.get("status") == "passed" and not sig, crash, why)


def run_texture_bounds(rom, expect, sav_dir, out):
    import emu_harness as E
    out = Path(out)
    if (out / "report.json").exists():       # --overwrite: texture-bounds refuses an existing report
        os.replace(out / "report.json", out / "report.previous.json")
    t0 = time.time()
    rc, _, err = E.spawn(["texture-bounds", "--rom", Path(rom).resolve(), "--sav",
                          (Path(sav_dir) / "full_bag_6mons.sav").resolve(), "--out", out.resolve(), "--case", "all",
                          "--expect", expect], timeout=900)
    try:
        rep = json.loads((out / "report.json").read_text())
    except (OSError, ValueError):
        return {"error": f"texture-bounds failed (rc {rc}): {err[-800:]}", "seconds": 0}
    return {"expect": expect, "rc": rc, "passed": rep.get("passed"), "error": rep.get("error"),
            "cases": [{"name": c["name"], "passed": c["passed"], "null_loads": c.get("trace", {}).get("null_loads"),
                       "failures": c.get("failures")} for c in rep.get("cases", [])],
            "report": str(out / "report.json"), "seconds": round(time.time() - t0, 1)}


def judge_texture_bounds(scenario, obs, ref=None):
    why = {k: obs.get(k) for k in ("expect", "passed", "cases", "error", "report")}
    ok = bool(obs.get("passed")) and obs.get("rc") == 0
    return _state(ok and obs.get("expect") == "fixed", ok and obs.get("expect") == "original", why)


def run_reflection(rom, expect, sav_dir, out):
    """emu_reflection.py (Bulbasaur following next to water) on one ROM: --expect original on a control, fixed
    on the ROM under test."""
    import emu_harness as E
    out = Path(out)
    if (out / "report.json").exists():       # --overwrite: reflection refuses an existing report
        os.replace(out / "report.json", out / "report.previous.json")
    t0 = time.time()
    rc, _, err = E.spawn(["reflection", "--rom", Path(rom).resolve(), "--sav",
                          (Path(sav_dir) / "market.sav").resolve(), "--out", out.resolve(), "--case", "all",
                          "--scene", "all", "--expect", expect], timeout=900)
    try:
        rep = json.loads((out / "report.json").read_text())
    except (OSError, ValueError):
        return {"error": f"reflection failed (rc {rc}): {err[-800:]}", "seconds": 0}
    return {"expect": expect, "rc": rc, "passed": rep.get("passed"), "error": rep.get("error"),
            "cases": [{"scene": c.get("scene"), "name": c["name"], "passed": c["passed"],
                       "null_returns": c.get("trace", {}).get("counts", {}).get("null_return", 0),
                       "failures": c.get("failures")} for c in rep.get("cases", [])],
            "report": str(out / "report.json"), "seconds": round(time.time() - t0, 1)}


def judge_reflection(scenario, obs, ref=None):
    why = {k: obs.get(k) for k in ("expect", "passed", "cases", "error", "report")}
    ok = bool(obs.get("passed")) and obs.get("rc") == 0
    return _state(ok and obs.get("expect") == "fixed", ok and obs.get("expect") == "original", why)


def judge_evolution(scenario, obs, ref=None):
    """Every case evolves (or, for the plain level-up, does not) with a valid checksum and learns its new-level
    moves, and no move is offered twice in one evolution; 'fixed': every evolution move learned (charizard_full:
    offered with 0xFFFF and learned in Tackle's place) and the plain level-up offers no evolution move;
    'original': no evolution move offered at all. The Toucannon cases (evolution move = the new level's move) and
    the plain level-up must come out the same on both."""
    cases, why, fixed, original = obs["cases"], {}, True, True
    for name, (species, _, moves, _, _, target, evo_moves, level_moves) in EVOLUTION_CASES.items():
        c = cases[name]
        after, offered = c["after"], [e["move"] for e in c["evo_calls"] if e["r0"] != 0]
        once = len(offered) == len(set(offered))
        base = (after["species"] == target and after["checksum_ok"] and once
                and all(mv in after["moves"] for mv in level_moves))
        learned = [mv for mv in evo_moves if mv in after["moves"]]
        why[name] = {"species": after["species"], "moves": after["moves"], "evo_calls": c["evo_calls"],
                     "evolution_moves_learned": learned, "no_move_offered_twice": once}
        if target == species:        # plain level-up: no evolution scene, never Air Slash
            ok = base and not c["evo_calls"] and EVOLUTION_LEVELUP_ONLY_FORBIDDEN not in after["moves"]
        elif name in EVOLUTION_DECLINE:   # offered once with four moves, given up: the moves unchanged
            ok = base and [e for e in c["evo_calls"] if e["r0"]] == [{"r0": 0xFFFF, "move": 690}] \
                and after["moves"] == list(moves)
        elif not evo_moves:          # the evolution move is the new level's move: learned once either way
            ok = base
        else:
            got = base and learned == list(evo_moves) and all(mv in offered for mv in evo_moves)
            if name == "charizard_full":
                got = got and {"r0": 0xFFFF, "move": 403} in c["evo_calls"] and TACKLE not in after["moves"]
            fixed &= got
            original &= base and not learned and not any(mv in offered for mv in evo_moves) \
                and (name != "charizard_full" or after["moves"] == list(moves))
            continue
        fixed &= ok
        original &= ok
    return _state(fixed, original, why)


def judge_trade_evo(scenario, obs, ref=None):
    """Every case went up exactly one level with a valid checksum, and Roggenrola evolved (the candy and the
    evolution path work on this ROM); 'fixed': Boldore became Gigalith and Gurdurr Conkeldurr; 'original': both
    stayed as they were (the hack's trade records)."""
    cases, why, fixed, original = obs["cases"], {}, True, True
    for name, (species, level, with_fix, without_fix) in TRADE_EVO_CASES.items():
        c = cases[name]
        before, after = c["before"], c["after"]
        sane = (before["species"] == species and before["level"] == level and after["level"] == level + 1
                and after["checksum_ok"])
        why[name] = {"species": [before["species"], after["species"]], "level": [before["level"], after["level"]],
                     "checksum_ok": after["checksum_ok"]}
        fixed &= sane and after["species"] == with_fix
        original &= sane and after["species"] == without_fix
    return _state(fixed, original, why)


def judge_stone_use(scenario, obs, ref=None):
    """Every case kept its level (a stone gives no level) with a valid checksum, and the Fire Stone control evolved
    (the Bag, the party menu and the evolution path work on this ROM); 'fixed': every item evolved its Pokemon;
    'original': only the Fire Stone did (the other items have no USE entry)."""
    cases, why, fixed, original = obs["cases"], {}, True, True
    for name, (species, level, _, with_fix, without_fix) in STONE_USE_CASES.items():
        c = cases[name]
        before, after = c["before"], c["after"]
        sane = before["species"] == species and before["level"] == level and after["level"] == level \
            and after["checksum_ok"]
        why[name] = {"species": [before["species"], after["species"]], "form": after.get("form"),
                     "checksum_ok": after["checksum_ok"]}
        fixed &= sane and after["species"] == with_fix and after.get("form", 0) == STONE_USE_FORM.get(name, 0)
        original &= sane and after["species"] == without_fix
    return _state(fixed, original, why)


def judge_petilil_evo(scenario, obs, ref=None):
    """The candy was used (level +1, valid checksum, form 1 either way); 'fixed': Hisuian Lilligant (549, form 1, the
    form's ability Hustle, Black Belt used up); 'original': the hack's Petilil (548, form 1)."""
    b, a, c = obs["before"], obs["after"], PETILIL_EVO
    sane = (b["species"] == c["species"] and b["level"] == c["level"] and a["level"] == c["level"] + 1
            and a["checksum_ok"] and a["form"] == 1)
    why = {"species": [b["species"], a["species"]], "form": a["form"], "ability": a["ability"], "item": a["item"],
           "level": [b["level"], a["level"]], "checksum_ok": a["checksum_ok"]}
    fixed = sane and a["species"] == c["fixed"]["species"] and a["ability"] == c["fixed"]["ability"] and a["item"] == 0
    original = sane and a["species"] == c["original"]["species"]
    return _state(fixed, original, why)


def run_battle_heal(rom, expect, sav_dir, out):
    """emu_battle_heal.py (Maxie's second wave: healing playback for a Pokemon Roar dragged out) on one ROM:
    --expect original on a control, fixed on the ROM under test."""
    import emu_harness as E
    out = Path(out)
    if (out / "report.json").exists():       # --overwrite: battle-heal refuses an existing report
        os.replace(out / "report.json", out / "report.previous.json")
    t0 = time.time()
    extra = []
    receipt = Path(rom).resolve().parent / "receipt.json"
    if receipt.exists():
        installation = json.loads(receipt.read_text())
        if Path(installation["output"]["path"]).resolve() != Path(rom).resolve():
            raise ValueError("adjacent difficulty receipt identifies another ROM")
        # The reproduction specifically uses a Potion. Native ALL restores
        # that fixture choice. The current Options interaction reaches the native
        # Roar branch without additional field time or battle outcome edits.
        extra = ["--difficulty-receipt", receipt, "--entry-delay", "0"]
    rc, _, err = E.spawn(["battle-heal", "--rom", Path(rom).resolve(), "--sav",
                          (Path(sav_dir) / "full_bag_6mons.sav").resolve(), "--out", out.resolve(),
                          "--expect", expect, *extra], timeout=900)
    try:
        rep = json.loads((out / "report.json").read_text())
    except (OSError, ValueError):
        return {"error": f"battle-heal failed (rc {rc}): {err[-800:]}", "seconds": 0}
    return {"expect": expect, "rc": rc, "passed": rep.get("passed"), "error": rep.get("error"),
            "difficulty_options": rep.get("difficulty_options"), "entry_delay": rep.get("entry_delay", 0),
            "failures": rep.get("failures"),
            "trials": [{k: t.get(k) for k in ("delay", "result", "skipped_heals", "bars_without_sprite",
                                              "null_sprite_reads")} for t in rep.get("trials", [])],
            "report": str(out / "report.json"), "seconds": round(time.time() - t0, 1)}


def judge_battle_heal(scenario, obs, ref=None):
    why = {k: obs.get(k) for k in ("expect", "passed", "trials", "failures", "error", "report")}
    ok = bool(obs.get("passed")) and obs.get("rc") == 0
    return _state(ok and obs.get("expect") == "fixed", ok and obs.get("expect") == "original", why)


def judge_multihit(scenario, obs, ref=None):
    """Per side, at the first frame of the faint: fixed = HpBarDone 1 and the hit bar at its new HP (value 0,
    HP field 0); original = HpBarDone 0 and the hit bar still draining (value != 0, HP field the HP before the
    hit). Enemy side, pixels: fixed = no jump back up and the box leaves empty; original = both seen."""
    why, fixed, original = {}, True, True
    for side, *_ in MULTIHIT_CASES:
        o = obs.get(side)
        if not o:
            return "unclear", {"error": obs.get("error", f"no {side} observation")}
        f, bars = o["faint"], o["hit_bars"]
        why[side] = {"hpbar_done": f["hpbar_done"], "hit_bars": bars, "pixel_jumps": o.get("pixel_jumps"),
                     "box_left_with_fill": o.get("box_left_with_fill")}
        if len(bars) != 1:
            return "unclear", dict(why, error=f"{side}: expected one hit HP bar, got {bars}")
        value, hp, _max, _damage = bars[0]
        fixed = fixed and f["hpbar_done"] == 1 and value == 0 and hp == 0
        original = original and f["hpbar_done"] == 0 and value != 0 and hp > 0
        if side == "enemy":
            fixed = fixed and not o["pixel_jumps"] and not o["box_left_with_fill"]
            original = original and bool(o["pixel_jumps"] or o["box_left_with_fill"])
    return _state(fixed, original, why)


JUDGES[("msgload", "msgload")] = judge_msgload
JUDGES.update({k: crop_judge(*v) for k, v in CROP_CHECKS.items()})
JUDGES[("trade-evo", "trade-evolutions-levelup")] = judge_trade_evo
JUDGES[("stone-use", "evolution-items-use")] = judge_stone_use
JUDGES[("petilil-evo", "petilil-hisuian-lilligant")] = judge_petilil_evo
JUDGES[("multihit-ko", "faint-waits-for-hp-bar")] = judge_multihit
# checks across the two runs of a fix (fixed ROM, control), after both judged right
PAIR_CHECKS = {("ivev", "ivev-panel"): pair_ivev, ("pcbox", "pcbox-name-width"): pair_pcbox}
JUDGES[("texture-bounds", "overworld-texture-frame-bounds")] = judge_texture_bounds
JUDGES[("reflection", "bulbasaur-reflection-boundary")] = judge_reflection
JUDGES[("evolution", "evolution-moves")] = judge_evolution
JUDGES[("battle-heal", "battle-heal-hpbar-switched-out")] = judge_battle_heal


# --------------------------------------------------------------------------------------------- runner
def scenario_fixes(scenario):
    return [fx for fx, scs in COVERAGE.items() if scenario in scs]


def disabled_fixes():
    """Fix ids that are off by default (fix.toml enabled = false): a normal build does not carry them."""
    import fixes as fixreg
    return {f["id"] for f in fixreg.load_all() if not f.get("enabled")}


def select(case):
    """--case: 'all', scenario names and/or fix ids -> the scenarios to run, with the fixes judged in each.
    'all' leaves out the fixes that are disabled (a normal build does not carry them) and the scenarios that only
    cover such fixes; name a disabled fix (or its scenario) to run it on a ROM built with it (build.py --only)."""
    if case == "all":
        off = disabled_fixes()
        out = {sc: [f for f in scenario_fixes(sc) if f not in off] for sc in ALL_SCENARIOS}
        return {sc: fixes for sc, fixes in out.items() if fixes or not scenario_fixes(sc)}
    out = {}
    for name in case.split(","):
        if name in ALL_SCENARIOS:
            out.setdefault(name, [])
            out[name] = sorted(set(out[name]) | set(scenario_fixes(name)))
        elif name in COVERAGE:
            for sc in COVERAGE[name]:
                out.setdefault(sc, [])
                out[sc] = sorted(set(out[sc]) | {name})
        elif name in UNCOVERED:
            raise ValueError(f"{name} has no scenario: {UNCOVERED[name]}")
        else:
            raise ValueError(f"unknown scenario or fix {name!r}; scenarios: {', '.join(ALL_SCENARIOS)}")
    return out


def dependents(fix_id, fixes=None):
    """The fix plus every enabled fix that requires it (directly or not): what --without must drop."""
    import fixes as fixreg
    fixes = fixes if fixes is not None else fixreg.load_all()
    drop, changed = {fix_id}, True
    while changed:
        changed = False
        for fx in fixes:
            if fx["id"] not in drop and set(fx.get("requires", [])) & drop:
                drop.add(fx["id"])
                changed = True
    return sorted(drop)


def control_path(controls, fix_id):
    return Path(controls) / f"no-{fix_id}.nds"


def build_control(fix_id, controls, armips=None, log=print):
    """build.py --no-patch --without <fix and its dependents> --out <controls>/no-<fix>.nds."""
    controls = Path(controls).resolve()   # build.py runs from the repo root
    controls.mkdir(parents=True, exist_ok=True)
    drop = dependents(fix_id)
    work = controls / f"work-no-{fix_id}"
    cmd = [sys.executable, str(TOOLS / "build.py"), "--no-patch", "--work-dir", str(work), "--out",
           str(control_path(controls, fix_id)), "--without", ",".join(drop)]
    if armips:
        cmd += ["--armips", armips]
    t0 = time.time()
    with open(controls / f"no-{fix_id}.log", "w", encoding="utf-8") as f:
        r = subprocess.run(cmd, cwd=WORK.parent, stdout=f, stderr=subprocess.STDOUT)
    if r.returncode:
        raise RuntimeError(f"control build for {fix_id} failed (exit {r.returncode}); log {controls}/no-{fix_id}.log")
    log(f"built control no-{fix_id} (--without {','.join(drop)}) in {time.time() - t0:.0f} s")
    return control_path(controls, fix_id)


def text_sha1(rom_path):
    """SHA-1 over the two message NARCs (check.TEXT_NARCS): a control must carry the same text as the build."""
    import check
    import msgtool
    rom = msgtool.load_rom(str(rom_path))
    h = hashlib.sha1()
    for path in check.TEXT_NARCS:
        h.update(hashlib.sha1(bytes(rom.files[rom.filenames.idOf(path)])).digest())
    return h.hexdigest()


def fixed_applied(rom, rom_report=None):
    """The fixes the fixed ROM was built with: its build report (--rom-report, or build_report.json next to the
    ROM when its rom.sha1 matches), else every enabled fix of the registry (a normal build)."""
    candidates = [Path(rom_report)] if rom_report else [Path(rom).parent / "build_report.json"]
    for rep_path in candidates:
        if rep_path.is_file():
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            if rep.get("rom", {}).get("sha1") == file_sha1(rom):
                return sorted(rep["fixes"]["applied"]), str(rep_path)
            if rom_report:
                raise ValueError(f"{rep_path} is not the report of {rom} (rom.sha1 differs)")
    import fixes as fixreg
    return sorted(f["id"] for f in fixreg.active_fixes()), "registry (every enabled fix)"


def control_problems(controls, fix_id, applied, text):
    """Why the control ROM no-<fix>.nds cannot be trusted as 'the build without <fix>' ([] when it can): its
    build report must be the file's, list exactly the fixed ROM's fixes minus dependents(fix), and the ROM must
    carry the same message text as the fixed ROM."""
    rom = control_path(controls, fix_id)
    rep_path = Path(controls) / f"work-no-{fix_id}" / "build_report.json"
    if not rom.is_file():
        return [f"{rom} is missing"]
    if not rep_path.is_file():
        return [f"{rep_path} is missing (built elsewhere?)"]
    rep = json.loads(rep_path.read_text(encoding="utf-8"))
    problems = []
    if rep.get("rom", {}).get("sha1") != file_sha1(rom):
        problems.append(f"{rep_path} is not the report of {rom.name} (rom.sha1 differs)")
    want = sorted(set(applied) - set(dependents(fix_id)))
    got = sorted(rep.get("fixes", {}).get("applied", []))
    if got != want:
        problems.append(f"applied fixes differ from the build minus {dependents(fix_id)}: extra "
                        f"{sorted(set(got) - set(want))}, missing {sorted(set(want) - set(got))}")
    if not problems and text_sha1(rom) != text:
        problems.append("its message text differs from the fixed ROM's (another tree)")
    return problems


def plan(selection, rom, cn, controls):
    """The runs: (scenario, label, rom). 'fixed' (the ROM under test), 'cn' (reference crops) and one control
    ('no-<fix>') per judged fix."""
    jobs = []
    for sc, fixes in selection.items():
        jobs.append((sc, "fixed", Path(rom)))
        if sc in SCENARIOS and SCENARIOS[sc][3]:
            jobs.append((sc, "cn", Path(cn)))
        for fx in fixes:
            jobs.append((sc, f"no-{fx}", control_path(controls, fx)))
    return jobs


def run_job(job, cn, sav_dir, out):
    import emu_harness as E
    sc, label, rom = job
    d = Path(out) / sc / label
    t0 = time.time()
    try:
        if sc == "msgload":
            obs = run_msgload(rom, cn, sav_dir, d)
        elif sc == "texture-bounds":
            obs = run_texture_bounds(rom, "fixed" if label == "fixed" else "original", sav_dir, d)
        elif sc == "reflection":
            obs = run_reflection(rom, "fixed" if label == "fixed" else "original", sav_dir, d)
        elif sc == "battle-heal":
            obs = run_battle_heal(rom, "fixed" if label == "fixed" else "original", sav_dir, d)
        else:
            obs = E.run_child(["fixes-child", "--scenario", sc, "--rom", Path(rom).resolve(), "--sav-dir",
                               Path(sav_dir).resolve(), "--out", d.resolve()], timeout=900, log=d / "child.log")
    except Exception as exc:          # a crash is an observation too: the judge sees no data
        obs = {"error": f"{type(exc).__name__}: {str(exc)[-800:]}"}
    obs.setdefault("seconds", round(time.time() - t0, 1))
    obs["wall_seconds"] = round(time.time() - t0, 1)
    return obs


def judge(selection, results):
    """Per fix: the state on the fixed ROM (every scenario covering it must say 'fixed') and on its control
    (every scenario must say 'original')."""
    rows = []
    for sc, fixes in selection.items():
        ref = results.get((sc, "cn"))
        for fx in fixes:
            row = {"fix": fx, "scenario": sc}
            for label, want in (("fixed", "fixed"), (f"no-{fx}", "original")):
                obs = results.get((sc, label))
                key = "fixed_rom" if label == "fixed" else "control"
                if obs is None:
                    row[key] = {"state": "error", "error": "not run"}
                    continue
                try:
                    state, why = JUDGES[(sc, fx)](sc, obs, ref)
                except Exception as exc:     # missing observations (a crashed run) cannot be judged
                    state, why = "error", {"error": obs.get("error") or f"{type(exc).__name__}: {exc}"}
                row[key] = {"state": state, "expected": want, "evidence": why, "seconds": obs.get("wall_seconds")}
            # a crop waiting for approval passes with 'pending' (it differs from the Chinese ROM's); the row says so
            row["pending_approval"] = row["fixed_rom"].get("state") == "pending"
            row["pass"] = (row["fixed_rom"].get("state") in ("fixed", "pending")
                           and row["control"].get("state") == "original")
            pair = PAIR_CHECKS.get((sc, fx))
            if pair and row["pass"]:
                ok, why = pair(results[(sc, "fixed")], results[(sc, f"no-{fx}")])
                row["pair"] = dict(why, ok=ok)
                row["pass"] = ok
            rows.append(row)
    return rows


BACKEND = "desmume"       # the scenarios use execution hooks and DeSmuME-approved crop digests (APPROVED)


def pin_backend():
    """Run every Harness of this process and its children on DeSmuME, whatever $EMU_HARNESS_EMULATOR says."""
    was = os.environ.get("EMU_HARNESS_EMULATOR")
    if was and was != BACKEND:
        print(f"note: fix scenarios run on {BACKEND}; ignoring EMU_HARNESS_EMULATOR={was}", file=sys.stderr)
    os.environ["EMU_HARNESS_EMULATOR"] = BACKEND


def run(a):
    from concurrent.futures import ThreadPoolExecutor
    pin_backend()
    out = Path(a.out).resolve()
    if (out / "fixes_report.json").exists() and not a.overwrite:
        raise ValueError(f"{out}/fixes_report.json exists; choose a new --out or pass --overwrite")
    selection = select(a.case) if isinstance(a.case, str) else a.case
    rom, cn, sav_dir = Path(a.rom).resolve(), Path(a.rom_cn).resolve(), Path(a.sav_dir).resolve()
    controls = Path(a.controls).resolve()
    t0 = time.time()
    built, provenance = [], {}
    applied, applied_from = fixed_applied(rom, a.rom_report)
    missing = sorted({f for fixes in selection.values() for f in fixes} - set(applied))
    if missing:
        raise ValueError(f"{rom.name} was built without {', '.join(missing)} ({applied_from}); a disabled fix is "
                         "judged only on a ROM built with it (build.py --only <the enabled fixes>,<fix>)")
    text = text_sha1(rom)
    for fx in sorted({f for fixes in selection.values() for f in fixes}):
        problems = ["--rebuild-controls"] if a.rebuild_controls else control_problems(controls, fx, applied, text)
        if problems:
            if not (a.build_controls or a.rebuild_controls):
                raise ValueError(f"control ROM no-{fx}.nds cannot be used: {'; '.join(problems)} "
                                 "(pass --build-controls to rebuild it)")
            build_control(fx, controls, a.armips)
            built.append(fx)
            problems = control_problems(controls, fx, applied, text)
            if problems:
                raise ValueError(f"rebuilt control no-{fx}.nds still does not match the fixed ROM: "
                                 + "; ".join(problems))
        provenance[fx] = "checked: build report, applied fixes, message text"
    inputs = {"rom": {"path": str(rom), "sha256": file_sha256(rom)}, "cn": {"path": str(cn), "sha256": file_sha256(cn)},
              "controls": {fx: {"path": str(control_path(controls, fx)),
                                "sha256": file_sha256(control_path(controls, fx)),
                                "without": dependents(fx)}
                           for fx in sorted({f for fixes in selection.values() for f in fixes})}}
    jobs = plan(selection, rom, cn, controls)
    print(f"{len(jobs)} runs, {a.jobs} at a time", flush=True)

    def go(job):
        obs = run_job(job, cn, sav_dir, out)
        print(json.dumps({"scenario": job[0], "rom": job[1], "seconds": obs.get("wall_seconds"),
                          **({"error": str(obs["error"])[:200]} if obs.get("error") else {})}), flush=True)
        return job, obs
    with ThreadPoolExecutor(max(1, min(a.jobs, 3))) as ex:
        results = {(job[0], job[1]): obs for job, obs in ex.map(go, jobs)}
    rows = judge(selection, results)
    inputs["fixed_applied_from"] = applied_from
    report = {"schema": 1, "emulator": BACKEND, "inputs": inputs, "controls_built": built, "controls_provenance": provenance, "seconds": round(time.time() - t0, 1),
              "pass": all(r["pass"] for r in rows), "fixes": rows,
              "pending_approval": sorted({CROP_CHECKS[(r["scenario"], r["fix"])][0] for r in rows
                                          if r.get("pending_approval")}),
              "uncovered": {fx: why for fx, why in UNCOVERED.items()},
              "observations": {f"{sc}/{label}": obs for (sc, label), obs in results.items()}}
    out.mkdir(parents=True, exist_ok=True)
    (out / "fixes_report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str))
    if getattr(a, "approval_dir", None):
        write_approval_dir(rows, results, a.approval_dir)
    for r in rows:
        label = ("PEND" if r.get("pending_approval") else "PASS") if r["pass"] else "FAIL"
        print(f"{label} {r['fix']:32s} {r['scenario']:15s} fixed ROM: "
              f"{r['fixed_rom'].get('state'):8s} control: {r['control'].get('state')}"
              + ("  (crop pending approval)" if r.get("pending_approval") else ""))
    print(json.dumps({"pass": report["pass"], "seconds": report["seconds"], "report": str(out / "fixes_report.json")}))
    return 0 if report["pass"] else 1


def write_approval_dir(rows, results, out_dir):
    """For each crop pending approval: <crop>_build.png (the fixed ROM's crop), <crop>_chinese.png (the untouched
    Chinese ROM's) and pending.json {crop: {fix, screen, box, build_digest, chinese_digest}} for the user to
    look at. The folder must be git-ignored (work/build): the images are game graphics."""
    import shutil
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pending = {}
    for r in rows:
        if not r.get("pending_approval"):
            continue
        sc, fx = r["scenario"], r["fix"]
        key, shot_key = CROP_CHECKS[(sc, fx)]
        for label, suffix in (("fixed", "build"), ("cn", "chinese")):
            shot = Path(results[(sc, label)][shot_key]["screenshot"])
            shutil.copyfile(shot.with_name(f"{shot.stem}_{key}_crop.png"), out_dir / f"{key}_{suffix}.png")
        ev = r["fixed_rom"]["evidence"]
        pending[key] = {"fix": fx, "scenario": sc, "screen": PENDING[key]["screen"], "box": list(CROPS[key]),
                        "build_digest": ev["digest"], "chinese_digest": ev["chinese_rom_digest"]}
    (out_dir / "pending.json").write_text(json.dumps(pending, indent=1, ensure_ascii=False) + "\n")
    return pending


def approve(run_dir, crops, by, digests_path=None):
    """Record the user's approval of pending crops: each crop's fixed-ROM digest from <run_dir>/fixes_report.json
    goes into emu_fixes_crops.json 'approved' (and leaves 'pending'). The run must have passed with the crop
    pending, i.e. the build's crop differs from the Chinese ROM's and the control showed the Chinese one."""
    path = Path(digests_path or CROP_DIGESTS)
    data = load_crop_digests(path)
    report = json.loads((Path(run_dir) / "fixes_report.json").read_text(encoding="utf-8"))
    rows = {CROP_CHECKS[(r["scenario"], r["fix"])][0]: r for r in report["fixes"]
            if (r["scenario"], r["fix"]) in CROP_CHECKS}
    done = {}
    for key in crops:
        if key not in data["pending"]:
            raise ValueError(f"{key} is not pending (pending: {', '.join(sorted(data['pending'])) or 'none'})")
        row = rows.get(key)
        if not row or not row.get("pass") or not row.get("pending_approval"):
            raise ValueError(f"{key}: the run {run_dir} has no passing row with this crop pending")
        ev = row["fixed_rom"]["evidence"]
        data["approved"][key] = {"digest": ev["digest"], "approved_by": by,
                                 "images": f"{Path(run_dir).name} (local, git-ignored): <crop>_build.png, "
                                           "<crop>_chinese.png of its approval folder"}
        del data["pending"][key]
        done[key] = ev["digest"]
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return done


def cmd_approve(a):
    done = approve(a.run, [c for c in a.crops.split(",") if c], a.by)
    for key, digest in done.items():
        print(f"approved {key}: {digest}")
    return 0


def add_approve_arguments(p):
    p.add_argument("--from", dest="run", required=True, help="the run folder (its fixes_report.json)")
    p.add_argument("--crops", required=True, help="comma list of pending crops the user approved")
    p.add_argument("--by", required=True, help="who approved and when, e.g. 'user, 2026-10-09'")


def cmd_child(a):
    pin_backend()
    obs = observe(a.scenario, a.rom, a.sav_dir, a.out)
    print("RESULT " + json.dumps(obs, default=str), flush=True)
    return 0


def _case_arg(value):
    try:
        return select(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def add_arguments(p, data):
    """The `fixes` subcommand of emu_harness.py; data = emu_harness.DATA (the checkout's work/ with ROMs)."""
    p.add_argument("--rom", required=True, help="the fixed ROM (a normal build)")
    p.add_argument("--rom-cn", default=str(data / "rom" / "origin_v4.0.3_cn.nds"),
                   help="the untouched Chinese ROM (reference crops, memcheck baseline)")
    p.add_argument("--controls", required=True, help="folder of control ROMs no-<fix>.nds")
    p.add_argument("--build-controls", action="store_true", help="build the missing control ROMs with build.py")
    p.add_argument("--rebuild-controls", action="store_true",
                   help="build every selected control ROM again (a control from an older tree proves nothing)")
    p.add_argument("--armips", help="armips for --build-controls (default: $ARMIPS, PATH)")
    p.add_argument("--case", default="all", type=_case_arg,
                   help="all, or scenario names / fix ids: " + ",".join(ALL_SCENARIOS))
    p.add_argument("--rom-report", help="build_report.json of --rom (default: next to the ROM, else the registry's "
                                        "enabled fixes): what each control must equal minus its fix")
    p.add_argument("--overwrite", action="store_true", help="reuse --out (a fixed run folder; files are replaced)")
    p.add_argument("--sav-dir", default=str(data / "build" / "memcheck"),
                   help="folder with full_bag_6mons.sav and route1_path_2mons.sav (read only; default "
                        "<checkout>/work/build/memcheck, the same folder as check.py --emu-saves)")
    p.add_argument("--out", default=str(data / "build" / "harness" / "fixes" / time.strftime("%Y%m%dT%H%M%S")))
    p.add_argument("--jobs", type=int, default=3, help="parallel emulator runs (at most 3)")
    p.add_argument("--approval-dir", help="write the crops pending approval here (<crop>_build.png, "
                                          "<crop>_chinese.png, pending.json); a git-ignored folder (work/build)")


def add_child_arguments(p):
    p.add_argument("--scenario", required=True, choices=tuple(SCENARIOS))
    p.add_argument("--rom", required=True)
    p.add_argument("--sav-dir", required=True)
    p.add_argument("--out", required=True)


if __name__ == "__main__":
    sys.path.insert(0, str(TOOLS))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    import emu_harness
    add_arguments(ap, emu_harness.DATA)
    sys.exit(run(ap.parse_args()))
