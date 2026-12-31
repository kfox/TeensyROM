# SPDX-License-Identifier: MIT
"""reuab.py's settings, its order of turns and its comparison, on a pretend board. No hardware needed:

  python3 -m unittest discover -s tools/bench
"""
import argparse, contextlib, io, unittest
from unittest import mock

import reuab
from reuram import COMMANDS, DAMAGED, LOG_HIGH, LOG_LOW, LOG_VALUE, LOGGED, PAR


class Settings(unittest.TestCase):
    def test_a_setting_is_a_transfer_and_its_commands(self):
        self.assertEqual(reuab.setting('fetch:10/tu7/te410')[1:], ('fetch', 10, ['tu7', 'te410']))

    def test_what_is_not_one_is_refused(self):
        for text in ('fetch', 'fetch:0', 'fetch:8193', 'copy:10', 'fetch:10/te', 'fetch:10/x410'):
            with self.subTest(text), self.assertRaises(argparse.ArgumentTypeError):
                reuab.setting(text)

    def test_each_goes_first_in_turn(self):
        self.assertEqual([reuab.turns(['a', 'b', 'c'], n) for n in range(4)],
                         [['a', 'b', 'c'], ['b', 'c', 'a'], ['c', 'a', 'b'], ['a', 'b', 'c']])


class Changes(unittest.TestCase):
    def test_the_clients_own_page_does_not_count(self):
        before, after = {0xC000: bytes(0x600)}, bytearray(0x600)
        after[0x0FF] = after[0x100] = after[0x4FF] = after[0x500] = 9
        self.assertEqual(reuab.changes(before, {0xC000: after}), [(0xC0FF, 9), (0xC500, 9)])

    def test_they_are_grouped_by_row(self):
        self.assertEqual(reuab.rows([(0x4010, 4), (0x4110, 4), (0x4020, 1)]), '$10 bits $04 x2, $20 bits $01 x1')

    def test_a_full_log_is_a_lower_bound(self):
        log = [(0x5000 + n, 1) for n in range(255)]
        self.assertEqual(reuab.how_many(log, log), 'at least 255 bytes changed')
        self.assertEqual(reuab.how_many(log[1:], log[1:]), '254 bytes changed')


class Board:
    """RAM, and a client that damages it while it fetches."""
    def __init__(self):
        self.ram, self.sent, self.count = bytearray(0x10000), [], 0

    def peek(self, at, length):
        self.count += 1
        self.ram[PAR + reuab.BLOCKS] = self.count & 0xFF
        return bytes(self.ram[at:at + length])

    def poke(self, at, data):
        self.ram[at:at + len(data)] = bytes(data)
        if at == reuab.COMMAND and data[0] == COMMANDS['fetch']:
            self.ram[0x5010] ^= 1
        return True

    def drain(self, secs):
        pass

    def wr(self, data):
        self.sent.append(data.decode())

    def text(self, idle):
        return f'Set to: {int(self.sent[-1][2:] or 0)}\n'


class RepairingBoard(Board):
    """Its client finds the damage and puts it right before the host looks, as reuram.a's check does."""
    def poke(self, at, data):
        super().poke(at, data)
        if self.ram[0x5010]:
            self.ram[0x5010] = 0
            self.ram[PAR + DAMAGED] = self.ram[PAR + LOGGED] = 1
            self.ram[LOG_LOW], self.ram[LOG_HIGH], self.ram[LOG_VALUE] = 0x10, 0x50, 0x10 ^ 0x50 ^ 1
        return True


class Compare(unittest.TestCase):
    def compare(self, board, *settings):
        clock = iter(range(1000))
        with mock.patch.object(reuab.time, 'sleep'), mock.patch.object(reuab.time, 'time', lambda: next(clock)), \
                mock.patch.object(reuab, 'start') as start, contextlib.redirect_stdout(io.StringIO()):
            tally = reuab.compare(board, [reuab.setting(each) for each in settings], 2 / 60, 8, False)
        return tally, start.call_count

    def test_only_the_setting_that_damages_is_counted(self):
        tally, _ = self.compare(Board(), 'none:10', 'fetch:10')
        self.assertEqual(tally, {'none:10': [1, 0, 0], 'fetch:10': [1, 1, 0]})

    def test_the_client_starts_afresh_after_damage_alone(self):
        self.assertEqual(self.compare(Board(), 'none:10', 'stash:10')[1], 1)
        self.assertEqual(self.compare(Board(), 'fetch:10', 'none:10')[1], 2)

    def test_damage_the_client_put_right_is_counted(self):
        self.assertEqual(self.compare(RepairingBoard(), 'fetch:10')[0], {'fetch:10': [1, 1, 0]})
        self.assertEqual(reuab.repaired(self.damaged_board()), [(0x5010, 1)])

    def damaged_board(self):
        board = RepairingBoard()
        board.poke(reuab.COMMAND, [COMMANDS['fetch']])
        return board

    def test_a_refused_write_ends_it(self):
        board = Board()
        board.poke = lambda at, data: False
        with self.assertRaises(SystemExit):
            self.compare(board, 'fetch:10')

    def test_the_defaults_come_back_before_the_ram_is_read(self):
        board = Board()
        self.compare(board, 'stash:10/tu7/te410/tf11')
        self.assertEqual(board.sent, ['tu7', 'te410', 'tf11', 'td', 'tu0', 'tf00'])

    def test_the_defaults_come_back_when_a_turn_is_cut_short(self):
        board = Board()
        poke = board.poke
        board.poke = lambda at, data: at != reuab.COMMAND and poke(at, data)
        with self.assertRaises(SystemExit):
            self.compare(board, 'fetch:10/te410/tf07')
        self.assertEqual(board.sent, ['te410', 'tf07', 'td', 'tf00'])

    def test_a_stopped_clients_log_is_not_believed(self):
        board = RepairingBoard()
        with mock.patch.object(reuab, 'blocks', return_value=7), mock.patch.object(reuab, 'repaired') as repaired:
            self.assertEqual(self.compare(board, 'fetch:10')[0], {'fetch:10': [1, 1, 1]})
        repaired.assert_not_called()

    def test_a_command_the_board_did_not_take_ends_it(self):
        board = Board()
        board.text = lambda idle: 'unknown\n'
        with self.assertRaises(SystemExit):
            self.compare(board, 'none:10/tu7')


if __name__ == '__main__':
    unittest.main()
