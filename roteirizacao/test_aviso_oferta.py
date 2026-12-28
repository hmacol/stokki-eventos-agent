# -*- coding: utf-8 -*-
"""
Botao Publicar (Hugo, 28/12): nao manda WhatsApp; so grava o texto pra copiar/colar e marca as ondas.

    py -3.11 -m unittest roteirizacao.test_aviso_oferta -v
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_RAIZ = Path(__file__).parent.parent
for _p in (str(_RAIZ), str(_RAIZ / "roteirizacao")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import avisar_motoristas_rotas as amr  # noqa: E402
from regras import ofertas_rota  # noqa: E402

DATA = date(2026, 12, 28)


def _m(agent_id, nome):
    return SimpleNamespace(agent_id=agent_id, nome=nome, telefone="11999999999")


class TestAvisoDaPublicacao(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.marcados = []
        for alvo, nome, valor in (
            (amr, "ARQUIVO_SAIDA_OFERTAS", Path(tmp.name) / "ofertas.txt"),
            (amr, "preparar_link_oferta", lambda *a: "http://link"),
            (ofertas_rota, "listar_liberacoes_pendentes",
             lambda *a, **k: [{"agent_id": i, "data_alvo": DATA.isoformat()} for i in (1, 2)]),
            (ofertas_rota, "marcar_avisados", self.marcados.extend),
        ):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)

    def avisar(self):
        return amr.notificar_oferta_motoristas([_m(1, "Ana"), _m(2, "Beto"), _m(3, "Caio")], DATA, {})

    def test_grava_o_texto_e_nao_promete_whatsapp(self):
        self.assertEqual(self.avisar(), {"aguardando_onda": 1, "arquivo": 2})
        self.assertEqual(len(self.marcados), 2)


if __name__ == "__main__":
    unittest.main()
