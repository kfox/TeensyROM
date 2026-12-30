# SPDX-License-Identifier: MIT
"""reuram.py's parameters, its reading of reuram.a's results, and its runs on a pretend C64. No hardware needed:

  python3 -m unittest discover -s tools/bench
"""
import contextlib, io, os, re, unittest
from unittest import mock

import reuram
from reuram import (COMMANDS, DONE, FINISHED, GO, LENGTH, PAR, STOP, damage_from, parameters, parse_args, report,
                    results_from, run, start, transfers_per_block)

CLIENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reuram.a')


def counted(blocks=0, checks=0, damaged=0, misses=0, logged=0):
    data = bytearray(reuram.RESULTS)
    data[reuram.BLOCKS:reuram.BLOCKS + 3] = blocks.to_bytes(3, 'little')
    data[reuram.CHECKS:reuram.CHECKS + 2] = checks.to_bytes(2, 'little')
    data[reuram.DAMAGED:reuram.DAMAGED + 3] = damaged.to_bytes(3, 'little')
    data[reuram.MISSES:reuram.MISSES + 3] = misses.to_bytes(3, 'little')
    data[reuram.LOGGED] = logged
    return bytes(data)


def row_copy(low, bit, pages):
    return [(page << 8 | low, low ^ page ^ bit) for page in pages]


class Client(unittest.TestCase):
    def setUp(self):
        with open(CLIENT, encoding='utf-8') as source:
            self.source = source.read()

    def test_the_offsets_are_the_clients(self):
        at = {name: int(value, 16) for name, value in re.findall(r'^(\w+) *= *par\+\$(\w+)', self.source, re.M)}
        ours = dict(marker='MARKER', go='GO', stop='STOP', done='DONE', length='LENGTH', blocks='BLOCKS',
                    checks='CHECKS', damaged='DAMAGED', misses='MISSES', logged='LOGGED')
        self.assertEqual({name: at[name] for name in ours}, {name: getattr(reuram, ours[name]) for name in ours})
        self.assertEqual((at['count'] - at['length'], at['command'] - at['length']), (2, 3))

    def test_the_addresses_are_the_clients(self):
        at = {name: int(value, 16) for name, value in re.findall(r'^(\w+) *= *\$(\w+)', self.source, re.M)}
        self.assertEqual((at['par'], at['loglo'], at['loghi'], at['logval']),
                         (PAR, reuram.LOG_LOW, reuram.LOG_HIGH, reuram.LOG_VALUE))


class Parameters(unittest.TestCase):
    def test_a_block_stays_in_its_window(self):
        for length in (1, 10, 32, 33, 255, 256, 5000, 8192):
            count = transfers_per_block(length)
            self.assertTrue(1 <= count <= 255 and length * count <= 8192, length)

    def test_they_are_in_the_clients_order(self):
        self.assertEqual(parameters('fetch', 0x0102), bytes([0x02, 0x01, 31, 0x91]))

    def test_only_none_leaves_the_transfer_out(self):
        self.assertEqual([kind for kind, command in COMMANDS.items() if not command & 0x80], ['none'])


class Report(unittest.TestCase):
    def test_a_clean_run_is_one_line_with_its_rate(self):
        lines, passed = report('fetch', 10, 60, results_from(counted(blocks=6350)), [], False, [])
        self.assertTrue(passed)
        self.assertEqual(lines, ['fetch    10 bytes, 60 s: 26988 transfers a second, 0 bytes of other RAM changed'])

    def test_a_row_copied_over_another_is_one_line(self):
        log = row_copy(0x80, 0x40, range(0x40, 0x80))
        lines, passed = report('fetch', 10, 60, results_from(counted(damaged=64)), log, False, [])
        self.assertFalse(passed)
        self.assertEqual(lines[1:], ['    low address byte $80, bits $40: 64 bytes'])

    def test_the_commonest_damage_comes_first(self):
        log = row_copy(0x12, 0x01, [0x50]) + row_copy(0x80, 0x40, range(0x40, 0x44))
        self.assertEqual(damage_from(log), [(0x80, 0x40, 4), (0x12, 0x01, 1)])

    def test_damage_past_the_log_is_said(self):
        lines, _ = report('stash', 10, 60, results_from(counted(damaged=1000)), row_copy(0x06, 0x40, range(255)), False, [])
        self.assertIn('the first 255', lines[1])

    def test_a_c64_that_stopped_fails_with_its_ram_whole(self):
        lines, passed = report('fetch', 10, 20, results_from(counted(blocks=5)), [], True, [])
        self.assertFalse(passed)
        self.assertIn('STOPPED', lines[0])

    def test_a_register_that_was_written_again_is_said_and_passes(self):
        lines, passed = report('stash', 10, 60, results_from(counted(misses=2)), [], False, [])
        self.assertTrue(passed)
        self.assertIn('2 REU registers', lines[0])


PROGRAM = bytes(range(200))


class PretendC64:
    """A Link's memory commands over RAM, with reuram.a's counters moving `rate` blocks each time they are read."""

    def __init__(self, stops_after=None, log=(), text='REU Size: 512K bytes\r\n'):
        self.mem, self.reads, self.stops_after, self.log, self.said = bytearray(0x10000), 0, stops_after, list(log), text
        self.mem[PAR] = reuram.READY
        self.mem[reuram.PROGRAM:reuram.PROGRAM + len(PROGRAM)] = PROGRAM

    @property
    def running(self):
        return self.stops_after is None or self.reads < self.stops_after

    def peek(self, addr, length):
        if addr == PAR and length == reuram.RESULTS:
            self.reads += self.running
            self.mem[PAR:PAR + length] = self.mem[PAR:PAR + 0x10] + counted(
                self.reads * 1000, damaged=len(self.log), logged=len(self.log))[0x10:]
        return bytes(self.mem[addr:addr + length])

    def poke(self, addr, data):
        self.mem[addr:addr + len(data)] = bytes(data)
        if self.mem[PAR + STOP] and self.running:
            self.mem[PAR + DONE] = FINISHED
            for n, (address, value) in enumerate(self.log):
                self.mem[reuram.LOG_LOW + n], self.mem[reuram.LOG_HIGH + n] = address & 0xFF, address >> 8
                self.mem[reuram.LOG_VALUE + n] = value
        return True

    def text(self, idle=0.3, timeout=5):
        said, self.said = self.said, ''
        return said

    def reset(self):
        pass

    drain = launch = lambda self, *args: None


class Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        self.now += 0.01
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Runs(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(reuram, 'time', Clock())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_run_ends_with_the_clients_last_check(self):
        log = row_copy(0x80, 0x40, range(0x40, 0x48))
        c64 = PretendC64(log=log)
        seconds, results, read, stopped, client, still, host_writes = run(c64, 'fetch', 10, 60, PROGRAM)
        self.assertEqual((read, results['damaged'], stopped), (log, 8, False))
        self.assertEqual((client, still, host_writes), ([], [], 0))
        self.assertAlmostEqual(seconds, 60, delta=1)
        self.assertEqual(bytes(c64.mem[PAR + LENGTH:PAR + LENGTH + 4]), parameters('fetch', 10))

    def test_a_c64_that_stops_ends_the_run_early(self):
        seconds, _, _, stopped, *_ = run(PretendC64(stops_after=2), 'fetch', 10, 600, PROGRAM)
        self.assertTrue(stopped)
        self.assertLess(seconds, 40)

    def test_a_c64_that_stops_after_the_last_look_is_noticed(self):
        c64 = PretendC64(stops_after=1)
        self.assertTrue(run(c64, 'fetch', 10, 5, PROGRAM)[3])

    def test_a_program_or_parameter_that_changed_fails_the_run(self):
        for at, bit in ((reuram.PROGRAM + 5, 0x02), (PAR + LENGTH + 3, 0x10)):
            c64 = PretendC64()
            c64.poke = lambda addr, data, poke=c64.poke: poke(addr, data) and (addr != PAR + GO or c64.flip(at, bit))
            c64.flip = lambda at, bit: c64.mem.__setitem__(at, c64.mem[at] ^ bit) or True
            lines, passed = report('fetch', 10, *run(c64, 'fetch', 10, 60, PROGRAM))
            self.assertFalse(passed)
            self.assertIn(f'${at:04X}', lines[-1])

    def test_ram_only_the_host_checks_fails_the_run(self):
        for at in (0x0200, 0x07F8, 0x1FFF, 0x8000, 0x9FFF, 0xC000, 0xC500, 0xCFFF):
            c64 = PretendC64()
            c64.poke = lambda addr, data, poke=c64.poke: poke(addr, data) and (addr != PAR + GO or c64.flip(at))
            c64.flip = lambda at: c64.mem.__setitem__(at, c64.mem[at] ^ 0x40) or True
            lines, passed = report('fetch', 10, *run(c64, 'fetch', 10, 60, PROGRAM))
            self.assertFalse(passed, hex(at))
            self.assertIn(f'${at:04X} $00 to $40', lines[-1])

    def test_host_writes_run_beside_it_and_their_target_is_not_damage(self):
        c64 = PretendC64()
        c64.sent = 0

        def wr(data):
            c64.sent += 1
            c64.mem[reuram.HOST_AT:reuram.HOST_AT + 16] = data[-16:]
        c64.wr, c64.status = wr, lambda timeout: (reuram.ACK, '')
        done = run(c64, 'none', 10, 5, PROGRAM, 16)
        lines, passed = report('none', 10, *done)
        self.assertTrue(passed, lines)
        self.assertTrue(done[-1] == c64.sent > 100)
        self.assertIn(f'beside {c64.sent} host writes', lines[0])

    def test_a_refused_host_write_ends_the_test(self):
        c64 = PretendC64()
        c64.wr, c64.status = lambda data: None, lambda timeout: (0, 'no')
        with self.assertRaises(SystemExit):
            run(c64, 'fetch', 10, 5, PROGRAM, 16)

    def test_an_reu_in_a_file_is_not_written_unasked(self):
        said = 'REU Size: 16384K bytes, kept in /geos.reu on the SD card, 504K of it in RAM\r\n'
        c64 = PretendC64(text=said)
        with self.assertRaises(SystemExit) as refused:
            start(c64, overwrite=False)
        self.assertIn('/geos.reu', str(refused.exception))
        self.assertEqual(c64.mem[PAR + GO], 0)
        start(PretendC64(text=said), overwrite=True)

    def test_no_reu_is_refused(self):
        with self.assertRaises(SystemExit) as refused:
            start(PretendC64(text='Loading IO handler: None\r\n'), overwrite=False)
        self.assertIn('no REU', str(refused.exception))


class Arguments(unittest.TestCase):
    def test_the_defaults_and_the_lists(self):
        args = parse_args([])
        self.assertEqual((args.types, args.length, args.seconds, args.repeat), (list(COMMANDS), [10], 60, 1))
        args = parse_args(['--types', 'fetch,none', '--length', '10,256'])
        self.assertEqual((args.types, args.length), (['fetch', 'none'], [10, 256]))

    def test_what_the_client_cannot_do_is_refused(self):
        for argv in (['--host-writes', '0'], ['--host-writes', '257'], ['--types', 'copy'], ['--length', '0'], ['--length', '8193'], ['--seconds', '0'],
                     ['--seconds', 'nan'], ['--repeat', '0']):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                parse_args(argv)


if __name__ == '__main__':
    unittest.main()
