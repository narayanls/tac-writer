"""
Testes da lista de modelos de IA (core/ai_models.py). Não acessam a rede.

    python3 -m unittest discover -s tests -v
"""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1] / 'usr' / 'share' / 'tac-writer'
if 'core' not in sys.modules:
    _core_pkg = types.ModuleType('core')
    _core_pkg.__path__ = [str(APP_DIR / 'core')]
    sys.modules['core'] = _core_pkg

from core import ai_models  # noqa: E402


class RecommendedModelTests(unittest.TestCase):

    def test_newest_flash_lite(self):
        models = ['gemini-3.8-flash', 'gemini-3.5-flash-lite', 'gemini-3.10-flash-lite',
                  'gemini-4.5-flash-lite-preview', 'gemini-flash-lite-latest']
        self.assertEqual(ai_models.recommended_model('gemini', models), 'gemini-3.10-flash-lite')
        self.assertEqual(
            ai_models.recommended_model('gemini', models + ['gemini-4.5-flash-lite']),
            'gemini-4.5-flash-lite')

    def test_newest_maritaca_nano(self):
        self.assertEqual(
            ai_models.recommended_model('maritaca', ['S5', 'S5-nano', 'sabia-4']), 'S5-nano')
        self.assertEqual(
            ai_models.recommended_model('maritaca', ['S5-nano', 'S6-nano']), 'S6-nano')

    def test_openrouter_and_empty_list(self):
        self.assertEqual(ai_models.recommended_model('openrouter', ['a/b']), 'openrouter/free')
        self.assertEqual(ai_models.recommended_model('gemini', []), 'gemini-3.5-flash-lite')


class FetchModelsTests(unittest.TestCase):

    def fetch(self, provider, *pages):
        with mock.patch.object(ai_models, '_get_json', side_effect=pages):
            return ai_models.fetch_models(provider, 'k')

    def test_gemini_filters_sorts_and_pages(self):
        def model(name, method='generateContent'):
            return {'name': f'models/{name}', 'supportedGenerationMethods': [method]}
        result = self.fetch(
            'gemini',
            {'models': [model('gemini-3.5-flash-lite'), model('gemini-3.1-flash-image'),
                        model('gemini-flash-latest'), model('gemma-4')], 'nextPageToken': 'p2'},
            {'models': [model('gemini-3.8-flash'), model('gemini-4-hydrogen'),
                        model('gemini-embedding-2', 'embedContent')]},
        )
        self.assertEqual(result, ['gemini-3.5-flash-lite', 'gemini-4-hydrogen',
                                  'gemini-3.8-flash', 'gemini-flash-latest'])

    def test_openrouter_free_first_and_text_only(self):
        result = self.fetch('openrouter', {'data': [
            {'id': 'a/pago'}, {'id': 'z/gratis:free'},
            {'id': 'b/imagem', 'architecture': {'output_modalities': ['image']}},
        ]})
        self.assertEqual(result, ['openrouter/free', 'z/gratis:free', 'a/pago'])

    def test_maritaca_nano_on_top(self):
        result = self.fetch('maritaca', {'data': [
            {'id': 'sabia-4'}, {'id': 'S5-free'}, {'id': 'S5'}, {'id': 'S5-nano'}]})
        self.assertEqual(result, ['S5-nano', 'S5', 'sabia-4'])

    def test_empty_list_is_an_error(self):
        with self.assertRaises(ValueError):
            self.fetch('maritaca', {})


if __name__ == '__main__':
    unittest.main()
