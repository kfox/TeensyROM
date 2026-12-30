#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Do REU transfers change C64 RAM they have nothing to do with?

  reuram.py [--types none,stash,fetch,swap,verify] [--length N,...] [--seconds S] [--repeat N]
            [--host-writes N] [--overwrite]

  --types       what to run, in order (default all five): none does everything but the transfer, and
                stash is C64 to REU, fetch REU to C64
  --length      bytes in each transfer, 1 to 8192 (default 10)
  --seconds     how long each run lasts (default 60)
  --repeat      times the whole list runs (default 1)
  --host-writes also write N bytes, 1 to 256, to $CF00 from the host all through each run, one write
                after another; with --types none those are the only transfers
  --overwrite   go ahead when the REU is kept in a file on the SD card

Needs a TR+ with Special IO set to an REU, acme on PATH and the C64 at the menu. Runs reuram.a, which
does transfers back to back, about 17,000 a second of 10 bytes, and checks $4000-$7FFF, which none of
them touches, about once a second. After each run it compares the client in C64 RAM with what was
loaded, and $0200-$1FFF, $8000-$9FFF and $C000-$CFFF with what they held before the run: a change
anywhere fails the run, whatever the client counted. Resets the C64 when done. It
overwrites 16K of the REU's bank 0: one kept in a file on the SD card is refused without --overwrite.

The damage found so far is mostly one low address byte (the DRAM's row) wrong over several pages, which
is how it is reported. docs/Architecture/DMA-Phi2-Timing.md has what is known about the cause.

A machine can be hit after one power-up and clean after the next, so one clean run clears neither the
machine nor the firmware. It comes and goes within a power-up too: to compare settings use reuab.py,
which takes them in turn.

The host reads a counter every 10 s, and each read is a short /DMA hold of its own; the none runs show
what those do. Prints the build banner and a line per run. Exits non-zero when RAM changed or the C64
stopped.
"""
import argparse, collections, os, subprocess, tempfile, time
from protocol import ACK, DRIVE_SD, WRITE_C64_MEM, to_board
from reustream import reu_from
from trlink import Link

REMOTE = '/REURAM.PRG'
PROGRAM = 0x0801
PAR = 0xC100
MARKER, GO, STOP, DONE, LENGTH = 0x00, 0x01, 0x02, 0x03, 0x04  # reuram.a's, from PAR
BLOCKS, CHECKS, DAMAGED, MISSES, LOGGED = 0x10, 0x13, 0x15, 0x18, 0x1B
RESULTS = 0x1C
LOG_LOW, LOG_HIGH, LOG_VALUE = 0xC200, 0xC300, 0xC400
READY, FINISHED = 0x5A, 0xA5
WINDOW = 0x2000
POLL_S = 10
LISTED = 8
# RAM that neither the client nor the transfers write, besides what the client watches
STILL = ((0x0200, PROGRAM), (PROGRAM, 0x2000), (0x8000, 0xA000), (0xC000, PAR), (0xC500, 0xD000))
HOST_AT = 0xCF00
COMMANDS = {'none': 0x11, 'stash': 0x90, 'fetch': 0x91, 'swap': 0x92, 'verify': 0x93}


def transfers_per_block(length):
    return min(255, WINDOW // length)


def parameters(kind, length):
    return length.to_bytes(2, 'little') + bytes([transfers_per_block(length), COMMANDS[kind]])


def results_from(block):
    number = lambda at, size: int.from_bytes(block[at:at + size], 'little')
    return {'blocks': number(BLOCKS, 3), 'checks': number(CHECKS, 2), 'damaged': number(DAMAGED, 3),
            'misses': number(MISSES, 3), 'logged': block[LOGGED]}


def damage_from(log):
    """[(low address byte, bits that changed, how many bytes)], most first, from (address, value found) pairs."""
    groups = collections.Counter((address & 0xFF, value ^ (address & 0xFF) ^ (address >> 8)) for address, value in log)
    return [(low, bits, count) for (low, bits), count in groups.most_common()]


def report(kind, length, seconds, results, log, stopped, client, still=(), host_writes=0):
    """(the lines to print, whether the run passed)."""
    rate = results['blocks'] * transfers_per_block(length) / seconds
    what = 'loops' if kind == 'none' else 'transfers'
    line = f"{kind:6} {length:4} bytes, {seconds:.0f} s: {rate:.0f} {what} a second, {results['damaged']} bytes of other RAM changed"
    if results['misses']:
        line += f", {results['misses']} REU registers read back wrong"
    if host_writes:
        line += f', beside {host_writes} host writes'
    if stopped:
        line += ', and the C64 STOPPED'
    lines = [line]
    if results['damaged'] > len(log):
        lines.append(f'    the first {len(log)}:')
    groups = damage_from(log)
    lines += [f'    low address byte ${low:02X}, bits ${bits:02X}: {count} bytes' for low, bits, count in groups[:LISTED]]
    if len(groups) > LISTED:
        lines.append(f'    and {len(groups) - LISTED} more kinds')
    if client:
        lines.append('    the test program itself was changed, so do not trust its counts: ' + ', '.join(
            f'${address:04X} ${was:02X} to ${now:02X}' for address, was, now in client[:LISTED]))
    if still:
        lines.append(f'    {len(still)} bytes changed in RAM only the host checks: ' + ', '.join(
            f'${address:04X} ${was:02X} to ${now:02X}' for address, was, now in still[:LISTED]))
    return lines, not (results['damaged'] or stopped or client or still)


def assemble(work):
    prg = os.path.join(work, 'reuram.prg')
    source = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reuram.a')
    subprocess.run(['acme', '-f', 'cbm', '-o', prg, source], check=True, cwd=work)
    return prg


def start(tr, overwrite):
    """The client loaded and waiting, with the REU cleared to be written."""
    tr.reset()
    time.sleep(7)
    tr.drain(0.5)
    tr.launch(REMOTE, DRIVE_SD)
    text, end = '', time.time() + 60  # the first start of a 16M REU makes its file
    while time.time() < end and not reu_from(text):
        text += tr.text(idle=0.5, timeout=2)
    reu = reu_from(text)
    if not reu:
        raise SystemExit('the board started no REU: set Special IO to one in Settings. It said:\n' + text.strip())
    if reu[1] and not overwrite:
        raise SystemExit(f'the REU is {reu[1]} on the SD card, and this test overwrites 16K of it. It has written '
                         'nothing yet. If you can lose what the file holds, add --overwrite')
    end = time.time() + 15
    while time.time() < end:
        time.sleep(0.5)
        try:
            if tr.peek(PAR + MARKER, 1)[0] == READY:
                return
        except SystemExit:
            pass
    raise SystemExit('the client never reported ready')


def read_results(tr):
    return results_from(tr.peek(PAR, RESULTS))


def read_log(tr, count):
    if not count:
        return []
    low, high, value = (tr.peek(at, count) for at in (LOG_LOW, LOG_HIGH, LOG_VALUE))
    return [(h << 8 | l, v) for l, h, v in zip(low, high, value)]


def client_changes(tr, program, asked):
    """[(address, what was there, what is there now)] for the program and the parameters it was given."""
    return [(at + n, was, now) for at, loaded in ((PROGRAM, program), (PAR + LENGTH, asked))
            for n, (was, now) in enumerate(zip(loaded, tr.peek(at, len(loaded)))) if was != now]


def still_ram(tr):
    return {at: tr.peek(at, end - at) for at, end in STILL}


def still_changes(before, after, program, host_bytes):
    """[(address, what was there, what is there now)], without the program, which client_changes has, or the host's target."""
    skipped = set(range(PROGRAM, PROGRAM + len(program))) | set(range(HOST_AT, HOST_AT + host_bytes))
    return [(at + n, was, now) for at in before for n, (was, now) in enumerate(zip(before[at], after[at]))
            if was != now and at + n not in skipped]


def host_write(tr, data):
    """WriteC64Mem without Link.poke's drain, which would leave three writes a second."""
    tr.wr(to_board(WRITE_C64_MEM) + to_board(HOST_AT) + to_board(len(data)) + data)
    if tr.status(6)[0] != ACK:
        raise SystemExit('the board refused a host write')


def wait(tr, seconds, host_bytes):
    """Lets the client run; returns how many host writes it had beside it."""
    if not host_bytes:
        time.sleep(seconds)
        return 0
    end, data, writes = time.time() + seconds, bytes(n * 7 & 0xFF for n in range(host_bytes)), 0
    while time.time() < end:
        host_write(tr, data)
        writes += 1
    return writes


def run(tr, kind, length, seconds, program, host_bytes=0):
    """One run on a client that is waiting: (seconds it ran, results, log, whether the C64 stopped, what changed in the client, what changed in
    the RAM only the host checks, host writes made)."""
    before = still_ram(tr)
    if not tr.poke(PAR + LENGTH, parameters(kind, length)) or not tr.poke(PAR + GO, [1]):
        raise SystemExit('the board refused the write that starts the run')
    began, blocks, stopped, host_writes = time.time(), -1, False, 0
    while not stopped and (left := seconds - (time.time() - began)) > 0:
        host_writes += wait(tr, min(POLL_S, left), host_bytes)
        now = read_results(tr)['blocks']
        stopped, blocks = now == blocks, now
    if not stopped:
        tr.poke(PAR + STOP, [1])
        end = time.time() + 10
        while tr.peek(PAR + DONE, 1)[0] != FINISHED and not stopped:
            stopped = time.time() > end
    ran = time.time() - began
    results = read_results(tr)
    return (ran, results, read_log(tr, results['logged']), stopped,
            client_changes(tr, program, parameters(kind, length)),
            still_changes(before, still_ram(tr), program, host_bytes), host_writes)


def host_bytes_value(text):
    number = int(text)
    if not 1 <= number <= 256:
        raise argparse.ArgumentTypeError('1 to 256')
    return number


def length_list(text):
    lengths = [int(n) for n in text.split(',')]
    if not all(1 <= n <= WINDOW for n in lengths):
        raise argparse.ArgumentTypeError(f'1 to {WINDOW}')
    return lengths


def type_list(text):
    kinds = text.split(',')
    if not set(kinds) <= set(COMMANDS):
        raise argparse.ArgumentTypeError('from ' + ', '.join(COMMANDS))
    return kinds


def at_least(least, kind):
    def value(text):
        number = kind(text)
        if not number >= least:
            raise argparse.ArgumentTypeError(f'{least} or more')
        return number
    return value


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--types', type=type_list, default=list(COMMANDS), metavar='TYPE,...')
    parser.add_argument('--length', type=length_list, default=[10], metavar='N,...')
    parser.add_argument('--seconds', type=at_least(1, float), default=60, metavar='S')
    parser.add_argument('--repeat', type=at_least(1, int), default=1, metavar='N')
    parser.add_argument('--host-writes', type=host_bytes_value, default=0, metavar='N')
    parser.add_argument('--overwrite', action='store_true')
    return parser.parse_args(argv)


def main():
    args = parse_args()
    failed = runs = 0
    with Link() as tr:
        print(tr.version(), flush=True)
        with tempfile.TemporaryDirectory() as work:
            prg = assemble(work)
            with open(prg, 'rb') as file:
                program = file.read()[2:]
            tr.post(prg, REMOTE)
        try:
            for _ in range(args.repeat):
                for length in args.length:
                    for kind in args.types:
                        start(tr, args.overwrite)
                        lines, passed = report(kind, length, *run(tr, kind, length, args.seconds, program, args.host_writes))
                        print('\n'.join(lines), flush=True)
                        runs, failed = runs + 1, failed + (not passed)
        finally:
            tr.reset()
            time.sleep(3)
            tr.delete(REMOTE)
    if failed:
        raise SystemExit(f'FAILED: {failed} of {runs} runs')
    print(f'passed: {runs} runs')


if __name__ == '__main__':
    main()
