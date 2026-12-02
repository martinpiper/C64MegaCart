#!/bin/bash
# Flashes a game into the cartridges of the five slot programmer, round after round, as the scripts in megabyter/ and
# gmod2/ call it. Each round:
#   1. waits for the button (the LED blinks): insert the cartridges first, then press it
#   2. checks with --detect that every slot holds the right cartridge type; if not, nothing is written and it waits
#      again. When --detect finds none, it looks again after 1 and 2 seconds without the button (seen on 2026-11-24:
#      the first --detect after a swap found no cartridge in 5 of 6 rounds, the second one all of them)
#   3. erases and writes the image with PiCartTool, the options of the cartridge type. The Gmod2 gets its EEPROM
#      written while its flash erases (--erasestart ... --erasewait)
#   4. compares every slot with the image followed by $ff (Gmod2: and the EEPROM), in the same run of PiCartTool
#      (--verify, --verifyserial)
#
# Usage: flash_game.sh megabyter <image.faf> [options]
#        flash_game.sh gmod2 <image.faf> <eeprom.fae> [options]
# Options: --once        one round without the button and without --detect (time_flash.sh)
#          --round       one round without the button, with the --detect check and the read back (the GUI starts the
#                        rounds of several programmers with one button); exit code 2: wrong cartridges, nothing written
#          --roundno <n> the number of the first round (default 1)
#          --slots <n>   the slots used, from the front (default 5)
#          --slotlist <list>  only these slots, for example 1,3,5 (cartridges in a case that do not fit next to each
#                        other); the slots between them must be empty: they get every write too, but are not checked
#          --noverify    no read back
#          --eraseifneeded  Megabyter: no erase when every slot is empty (new cartridges; PiCartTool --eraseifneeded).
#                        A flash whose erase was interrupted can read empty and still not be erased properly, so this
#                        is not the default
# PICARTTOOL=<path> uses another PiCartTool (for example the simulator).
# In the cartridge repository PiCartTool is in C64MegaCart/PiCartTool/; the GUI folder of C64MegaCart (PiCartToolGUI/)
# has a copy of this script, PiCartTool is in ../PiCartTool/ there.

R=$(dirname "$(readlink -f "$0")")
if [ -d "$R/C64MegaCart" ]; then
	P=${PICARTTOOL:-$R/C64MegaCart/PiCartTool/PiCartTool}
else
	P=${PICARTTOOL:-$(dirname "$R")/PiCartTool/PiCartTool}
fi
LOG=${TMPDIR:-/tmp}/flash_game
mkdir -p "$LOG"

type=${1:?Usage: $0 <megabyter|gmod2> <image.faf> [eeprom.fae] [--once] [--slots n] [--noverify]}
image=${2:?image missing}
shift 2
# --latchpulse 8: the Megabyter and the Gmod2 read right from 4 on (2026-11-27, --verify of 5 slots), so 8 is twice
# that and about 12 % faster than the default 16 (which an EasyFlash 1 needs: it failed with 8); every round is compared
case "$type" in
	megabyter)
		name="Megabyter"; pattern="Megabyter "; options="--cfwcl --cfwdci 2 --crdms 0 --cfwec --latchpulse 8"; banks=128; eeprom="" ;;
	gmod2)
		name="Gmod2"; pattern="Gmod2 (flash ID"; options="--cfwec --cfct 1 --latchpulse 8"; banks=64
		eeprom=${1:?EEPROM file missing}; shift ;;
	*)
		echo "Unknown cartridge type $type (megabyter or gmod2)"; exit 1 ;;
esac

once=0; slots=5; verify=1; list=""; button=1; check=1; first=1; ifneeded=0
while [ $# -gt 0 ]; do
	case "$1" in
		--once) once=1; button=0; check=0 ;;
		--round) once=1; button=0; check=1 ;;
		--roundno) first=$2; shift ;;
		--slots) slots=$2; list=""; shift ;;
		--slotlist) list=$2; shift ;;
		--noverify) verify=0 ;;
		--eraseifneeded) ifneeded=1 ;;
		*) echo "Unknown option $1"; exit 1 ;;
	esac
	shift
done
# The slots used, 1 to 5: those of --slotlist, or 1 to --slots
if [ -n "$list" ]; then
	used=$(echo "$list" | tr ',+-' '   ' | tr ' ' '\n' | grep -E '^[1-5]$' | sort -un | tr '\n' ' ')
	[ -n "$used" ] || { echo "--slotlist needs the slots 1 to 5, for example 1,3,5"; exit 1; }
	slotarg="--slotlist $(echo $used | tr ' ' ',')"
else
	used=$(seq 1 "$slots" | tr '\n' ' ')
	slotarg="--slots $slots"
fi
nused=$(echo $used | wc -w)
for f in "$image" $eeprom; do
	[ -f "$f" ] || { echo "$f not found"; exit 1; }
done

# What PiCartTool does in a round, in one run: erase, write and, unless --noverify, the comparison of every slot
if [ "$type" = megabyter ]; then
	erase="--erase"; [ $ifneeded = 1 ] && erase="--eraseifneeded $banks"
	write="--cfub $erase --write $image"
else
	[ $ifneeded = 1 ] && echo "--eraseifneeded is only for the Megabyter: the Gmod2 writes its EEPROM while its flash erases"
	write="--erasestart --eraseserial --writeserial $eeprom --erasewait --write $image"
fi
if [ $verify = 1 ]; then
	write="$write --verify $banks $image"
	[ -n "$eeprom" ] && write="$write --verifyserial $eeprom"
fi

# Number of the slots used that hold the cartridge type, from a --detect log
count() { local n=0 s; for s in $used; do grep -q "^Programmer slot $s: $pattern" "$1" && n=$((n + 1)); done; echo $n; }
# Slots not used that are not empty: they get every write, but are not checked
others() { local s; for s in 1 2 3 4 5; do case " $used " in *" $s "*) continue ;; esac; grep "^Programmer slot $s: " "$1" | grep -v ": empty"; done; }

round=$((first - 1)); good=0; bad=0
echo "$(basename "$image") on $nused ${name}s (slots $(echo $used | tr ' ' ',')), $( [ $once = 1 ] && echo "one round" || echo "round after round, Ctrl-C ends it")"
while true; do
	round=$((round + 1))
	if [ $check = 1 ]; then
		echo
		if [ $button = 1 ]; then
			echo ">>> Round $round: insert $nused ${name}s (slots $(echo $used | tr ' ' ',')), then press the button (the LED blinks)"
			"$P" --waitbutton > /dev/null 2>&1 < /dev/null
		else
			echo ">>> Round $round: $nused ${name}s (slots $(echo $used | tr ' ' ','))"
		fi
		found=0
		for wait in 0 1 2; do
			sleep $wait
			"$P" --detect > "$LOG/detect.log" 2>&1 < /dev/null
			found=$(count "$LOG/detect.log")
			[ "$found" != 0 ] && break
			cp "$LOG/detect.log" "$LOG/detect-none-$(date +%Y%m%d-%H%M%S).log"
			[ $wait -lt 2 ] && echo "    --detect found no $name, again in $((wait + 1)) s"
		done
		if [ "$found" != "$nused" ]; then
			echo "!!! Only $found of $nused slots hold a $name, nothing was written:"
			for s in $used; do grep "^Programmer slot $s: " "$LOG/detect.log" | grep -v ": $pattern"; done | sed 's/^/    /'
			[ $button = 0 ] && exit 2
			round=$((round - 1))
			continue
		fi
		if [ -n "$(others "$LOG/detect.log")" ]; then
			echo "!!! A cartridge in a slot that is not used, it would be written but not checked; nothing was written:"
			others "$LOG/detect.log" | sed 's/^/    /'
			[ $button = 0 ] && exit 2
			round=$((round - 1))
			continue
		fi
	fi

	# Erase, write and compare, with the output of PiCartTool; the "Verify" lines become the "Slot" lines below
	# stdbuf: PiCartTool writes into a pipe line by line, so its messages (also "Error! Waiting for button...") show at once
	unbuffered=""; command -v stdbuf > /dev/null && unbuffered="stdbuf -oL"
	$unbuffered "$P" $slotarg $options $write 2>&1 < /dev/null | tee "$LOG/write.log" | grep --line-buffered -v -e "^\.*$" -e "^Verify\( serial\)\? slot "
	code=${PIPESTATUS[0]}
	if grep -q "^Unknown argument: --\(verify\|verifyserial\|erasestart\|erasewait\|eraseifneeded\)" "$LOG/write.log"; then
		echo "!!! This PiCartTool does not know the options of flash_game.sh: build it again with build_picarttool.sh"
	fi
	# An exit code that the comparison below does not explain: PiCartTool did not start, the erase did not end, ...
	if [ "$code" != 0 ] && { [ $verify = 0 ] || ! grep -q "^Verify.* slot [1-5]: FAIL" "$LOG/write.log"; }; then
		echo "!!! PiCartTool ended with exit code $code while writing"
	fi

	if [ $verify = 1 ]; then
		ok=0
		for slot in $used; do
			# Right only with an OK of PiCartTool for every part: a slot without its line counts as wrong
			flash=$(sed -n "s/^Verify slot $slot: //p" "$LOG/write.log" | tail -1)
			result="flash ${flash:-FAIL, not compared}"; right=1
			case "$flash" in OK*) ;; *) right=0 ;; esac
			if [ -n "$eeprom" ]; then
				serial=$(sed -n "s/^Verify serial slot $slot: //p" "$LOG/write.log" | tail -1)
				result="$result, EEPROM ${serial:-FAIL, not compared}"
				case "$serial" in OK*) ;; *) right=0 ;; esac
			fi
			echo "    Slot $slot: $result"
			if [ $right = 1 ]; then ok=$((ok + 1)); good=$((good + 1)); else bad=$((bad + 1)); fi
		done
		echo "=== Round $round: $ok of $nused right ($good right, $bad wrong so far)$( [ $once = 0 ] && echo ". Take them out.")"
	else
		echo "=== Round $round written (no read back)"
	fi
	[ $once = 1 ] && break
done
[ $bad = 0 ]
