"""Migration and comment-text persistence; independent of Google APIs."""
import unittest
from helpers import CHANNEL, A, B, TempCase
from ytcomment.storage import State

class CompactHistoryTests(TempCase):
    def test_comment_text_survives_restart(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'sent', 'C_A', comment_text='Спасибо за видео!')
        state = State(self.files)
        self.assertEqual(state.get(CHANNEL, A)['comment_text'], 'Спасибо за видео!')
    def test_old_records_are_supported(self):
        state = State(self.files)
        state.record(CHANNEL, B, 'sent', 'C_B')
        state = State(self.files)
        self.assertEqual(state.get(CHANNEL, B).get('comment_text', ''), '')
    def test_oversized_comment_is_rejected_on_reload(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'sent', 'C_A')
        state.get(CHANNEL, A)['comment_text'] = 'x' * 10001
        state.save()
        with self.assertRaises(ValueError):
            State(self.files)

if __name__ == '__main__': unittest.main()
