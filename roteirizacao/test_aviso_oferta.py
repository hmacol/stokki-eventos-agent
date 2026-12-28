# -*- coding: utf-8 -*-
"""
Aviso do botao Publicar (Hugo, 28/12): quem manda o WhatsApp e nucleo/push_ofertas.py (OpenWA); o
botao so informa quem vai receber.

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
from nucleo import banco, push_ofertas  # noqa: E402
from regras import ofertas_rota  # noqa: E402

DATA = date(2026, 12, 28)


def _m(agent_id, nome):
    return SimpleNamespace(agent_id=agent_id, nome=nome, telefone="11999999999")


class TestAvisoDaPublicacao(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.ligado, self.recebem, self.marcados = True, [{"agent_id": 1}], []
        for alvo, nome, valor in (
            (amr, "ARQUIVO_SAIDA_OFERTAS", Path(tmp.name) / "ofertas.txt"),
            (amr, "preparar_link_oferta", lambda *a: "http://link"),
            (amr.chaves_sistema, "ligado", lambda *a: self.ligado),
            (banco, "conectar", mock.MagicMock()),
            (push_ofertas, "_quem_recebe_whatsapp", lambda *a: self.recebem),
            (ofertas_rota, "listar_liberacoes_pendentes",
             lambda *a, **k: [{"agent_id": i, "data_alvo": DATA.isoformat()} for i in (1, 2)]),
            (ofertas_rota, "marcar_avisados", self.marcados.extend),
        ):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)

    def avisar(self):
        return amr.notificar_oferta_motoristas([_m(1, "Ana"), _m(2, "Beto"), _m(3, "Caio")], DATA, {})

    def test_conta_quem_a_rotina_vai_avisar_e_nomeia_quem_fica_sem(self):
        self.assertEqual(self.avisar(), {"whatsapp": 1, "sem_whatsapp": ["Beto"], "aguardando_onda": 1, "arquivo": 2})
        self.assertEqual(len(self.marcados), 2)

    def test_chave_desligada_nao_promete_whatsapp(self):
        self.ligado = False
        r = self.avisar()
        self.assertEqual((r["whatsapp"], r["sem_whatsapp"]), (0, ["Ana", "Beto"]))


if __name__ == "__main__":
    unittest.main()
