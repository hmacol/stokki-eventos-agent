"""Filtro 'fora de SP e Grande SP' do planejamento (Hugo, 14/12). Rodar: py -3.11 -m unittest roteirizacao.test_fora_regiao_sp"""
import unittest
from roteirizacao.notificar_area_nao_atendida import fora_regiao_sp

SP = (-23.55, -46.63)


def _roda(uf, coords, raio=35.0):
    dist = lambda la, lo, la2, lo2: ((la - la2) ** 2 + (lo - lo2) ** 2) ** 0.5 * 111  # km aprox
    return fora_regiao_sp({"id": 1}, SP, lambda s: uf, lambda s, k: coords, dist, raio, None)


class ForaRegiaoSpTest(unittest.TestCase):
    def test_outro_estado_e_fora(self):
        self.assertTrue(_roda("RJ", None))

    def test_sp_perto_e_dentro(self):
        self.assertFalse(_roda("SP", (-23.50, -46.70)))      # ~9 km

    def test_interior_de_sp_e_fora(self):
        self.assertTrue(_roda("SP", (-22.90, -47.06)))       # Campinas, ~90 km

    def test_sem_uf_e_sem_coordenada_nao_esconde(self):
        self.assertFalse(_roda(None, None))

    def test_sem_uf_mas_longe_pela_coordenada_e_fora(self):
        self.assertTrue(_roda(None, (-22.90, -47.06)))


if __name__ == "__main__":
    unittest.main()
