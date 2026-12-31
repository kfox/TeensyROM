#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Which of several REU transfer settings change C64 RAM? They take turns, so drift hits them alike.

  reuab.py [--minutes M] [--seconds S] [--overwrite] TYPE:LENGTH[/tCMD...] ...
  reuab.py none:10 fetch:10/tu0/tl0 fetch:10/tu7/tl3/te410

  TYPE       none, stash, fetch, swap or verify, as reuram.py has them
  tCMD       serial timing commands sent before the turn, each a letter pair and its digits (Dbg_SerTimChg)
  --minutes  how long to go on, in whole turns (default 4)
  --seconds  how long each turn's transfers run (default 8)

The damage REU transfers do comes and goes within a power-up, so settings run one after another cannot be
compared. Here one run of reuram.a goes through them all in turn, starting one further along each round,
and the host compares all the RAM the transfers leave alone after each turn, and takes from the client what it
found changed in $4000-$7FFF and put right before that, unless the C64 stopped. While the host reads, the
client does no transfers, the timings are the defaults (td), and the DbgREUIdleDrive switches the setting named
(tu tg tz tf tt tl) are back at 0. Only to stays as set: name it in every setting if one changes it.

A quiet power-up shows nothing about any setting: count only those where the known bad one failed, and
include none as a control. Resets the C64 when done, and overwrites 16K of the REU's bank 0: one kept in a
file on the SD card is refused without --overwrite.
"""
import argparse, collections, re, tempfile, time
from reuram import (BLOCKS, COMMANDS, GO, LENGTH, PAR, REMOTE, STILL, WINDOW, assemble, at_least, parameters, read_log,
                    read_results, start)
from trlink import Link

WATCHED = 0x4000, 0x8000
COMMAND = PAR + LENGTH + 3
CLIENT_LOGS = PAR, 0xC500
LISTED = 5
LOG_HOLDS = 255  # reuram.a's
STAYS_AFTER_TD = re.compile(r't[ugzftl]\d+')
Setting = collections.namedtuple('Setting', 'name kind length commands')


def setting(text):
    transfer, *commands = text.split('/')
    match = re.fullmatch(r'(\w+):(\d+)', transfer)
    if not match or match[1] not in COMMANDS or not 1 <= int(match[2]) <= WINDOW:
        raise argparse.ArgumentTypeError(f'{transfer}: a type from {", ".join(COMMANDS)}, a colon and 1 to {WINDOW}')
    for command in commands:
        if not re.fullmatch(r't[a-z]\d+', command):
            raise argparse.ArgumentTypeError(f'{command}: a t, a letter and digits')
    return Setting(text, match[1], int(match[2]), commands)


def turns(settings, number):
    """The settings in round `number`'s order."""
    first = number % len(settings)
    return settings[first:] + settings[:first]


def changes(before, after):
    """[(address, bits)] outside the client's own parameters and logs."""
    return [(at + n, was ^ now) for at in before for n, (was, now) in enumerate(zip(before[at], after[at]))
            if was != now and not CLIENT_LOGS[0] <= at + n < CLIENT_LOGS[1]]


def repaired(tr):
    """[(address, bits)] the client logged since it started."""
    return [(at, value ^ (at & 0xFF) ^ (at >> 8)) for at, value in read_log(tr, read_results(tr)['logged'])]


def how_many(changed, logged):
    return f"{'at least ' if len(logged) == LOG_HOLDS else ''}{len(changed)} bytes changed"


def put(tr, at, data):
    if not tr.poke(at, data):
        raise SystemExit(f'the board refused a write to ${at:04X}')


def rows(changed):
    groups = collections.Counter((address & 0xFF, bits) for address, bits in changed)
    return ', '.join(f'${low:02X} bits ${bits:02X} x{count}' for (low, bits), count in groups.most_common(LISTED))


def dump(tr):
    regions = [*STILL, WATCHED]
    return {at: b''.join(tr.peek(part, min(0x1000, end - part)) for part in range(at, end, 0x1000)) for at, end in regions}


def blocks(tr):
    return int.from_bytes(tr.peek(PAR + BLOCKS, 3), 'little')


def send(tr, command):
    tr.drain(0.05)
    tr.wr(command.encode())
    answer = tr.text(idle=0.1)
    digits = re.search(r'\d+$', command)
    if digits and f'Set to: {int(digits[0])}' not in answer:
        raise SystemExit(f'the board did not take {command}. It said:\n{answer.strip()}')


def undo(commands):
    """The host's own DMA obeys the switches td leaves alone: with tf07 it cannot even load the client."""
    return ['td'] + [re.sub(r'\d', '0', each) for each in commands if STAYS_AFTER_TD.fullmatch(each)] if commands else []


def take_turn(tr, turn, seconds):
    """(RAM after it, whether the client still runs)."""
    put(tr, PAR + LENGTH, parameters('none', turn.length))
    time.sleep(0.05)
    sent = []
    try:
        for command in turn.commands:
            send(tr, command)
            sent.append(command)
        put(tr, COMMAND, [COMMANDS[turn.kind]])
        time.sleep(seconds)
    finally:
        for command in undo(sent):
            send(tr, command)
    put(tr, COMMAND, [COMMANDS['none']])
    time.sleep(1.2)
    after, count = dump(tr), blocks(tr)
    time.sleep(0.05)
    return after, blocks(tr) != count


def begin(tr, overwrite):
    start(tr, overwrite)
    put(tr, PAR + LENGTH, parameters('none', 10))
    put(tr, PAR + GO, [1])
    time.sleep(1)
    return dump(tr)


def compare(tr, settings, minutes, seconds, overwrite):
    """{setting name: [turns, turns that damaged RAM or stopped the client, turns that stopped it]}"""
    tally = {each.name: [0, 0, 0] for each in settings}
    end, number, before = time.time() + 60 * minutes, 0, None
    while time.time() < end:
        for turn in turns(settings, number):
            before = before or begin(tr, overwrite)
            after, runs = take_turn(tr, turn, seconds)
            logged = repaired(tr) if runs else []  # a stopped client's log may be damaged too
            changed = sorted({**dict(changes(before, after)), **dict(logged)}.items())
            count = tally[turn.name]
            count[0] += 1
            count[1] += bool(changed) or not runs
            count[2] += not runs
            print(time.strftime('%H:%M:%S'), turn.name, how_many(changed, logged), '' if runs else 'and the C64 STOPPED',
                  rows(changed), flush=True)
            before = after if runs and not changed else None
        number += 1
    return tally


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('settings', type=setting, nargs='+', metavar='TYPE:LENGTH[/tCMD...]')
    parser.add_argument('--minutes', type=at_least(0.1, float), default=4, metavar='M')
    parser.add_argument('--seconds', type=at_least(1, float), default=8, metavar='S')
    parser.add_argument('--overwrite', action='store_true')
    return parser.parse_args(argv)


def main():
    args = parse_args()
    with Link() as tr:
        print(tr.version(), flush=True)
        with tempfile.TemporaryDirectory() as work:
            tr.post(assemble(work), REMOTE)
        try:
            tally = compare(tr, args.settings, args.minutes, args.seconds, args.overwrite)
        finally:
            tr.reset()
            time.sleep(3)
            tr.delete(REMOTE)
    for name, (count, damaged, stopped) in tally.items():
        print(f'{name}: {damaged} of {count} turns damaged RAM or stopped the C64, {stopped} of them stopped it')


if __name__ == '__main__':
    main()
