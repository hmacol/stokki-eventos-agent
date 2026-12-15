# -*- coding: utf-8 -*-
"""
chaves_sistema.py

Chaves de liga/desliga do sistema, decididas num ponto so: tela > config > padrao.
Spec: docs/superpowers/specs/2026-11-30-tela-liberacoes-design.md.

  1. Registro na tela (tabela chaves_sistema)  -> vale ele
  2. Valor no config (interpretado como o ponto de leitura sempre fez)
  3. Padrao que o codigo ja usava quando a chave nao existe

A leitura nao cria o banco nem tabela (abre o banco em modo somente leitura) e
nunca levanta por erro de banco: vale o config, com aviso no log. So a tela
(conectar/definir/seguir_config) escreve. Cache de poucos segundos por
processo; definir/seguir_config invalidam na hora no processo que gravou.
CHAVES_SISTEMA_IGNORAR_TELA=1 (so o valor 1) ignora a tela (testes dos modulos antigos).
"""
import logging
import os
import sqlite3
import time
import unicodedata
from contextlib import closing
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).parent
DB_PATH = _RAIZ / "dados" / "dados.db"
CACHE_SEGUNDOS = 5

GRUPOS = ("Motoristas", "Portal do cliente", "Galpão, Stokki e impressão",
          "Financeiro e escritório", "Avisos internos")

_G_MOT, _G_POR, _G_GAL, _G_FIN, _G_AVI = GRUPOS

# Desligar essas chaves para a operacao (confirmacao ao desligar).
_CONFIRMA_DESLIGAR = {
    "portal_cliente.envios.bloqueio_area_ativo",
    "api_motorista.ponte_vuupt.ativo",
    "api_motorista.ponte_vuupt.todos",
    "whatsapp_notificacoes.ativo",
}
# O que acontece ao DESLIGAR (o efeito_externo descreve o que acontece ao ligar).
_EFEITO_DESLIGAR = {
    "portal_cliente.envios.bloqueio_area_ativo":
        "passam a entrar no envio pedidos de destino fora da região atendida, sem ficar seguros",
    "api_motorista.ponte_vuupt.ativo":
        "os motoristas deixam de operar a rota pelo app e a Vuupt deixa de receber o que eles fazem",
    "api_motorista.ponte_vuupt.todos":
        "só os motoristas listados em agentes continuam operando a rota pelo app; os demais deixam de operar",
    "whatsapp_notificacoes.ativo":
        "param os avisos por WhatsApp (OpenWA) à equipe, a motoristas e a clientes",
}
# Leitura "texto": como regras.preferencias_motoristas._parse_bool. "estrito": so True.
# "texto_estrito": so True ou "true"/"sim"/"1" (a string "false" do config nao liga), como ciencia_dedicado fazia.
_LEITURA_TEXTO = {"atualizacao_motoristas.ativo", "atualizacao_motoristas.renomear_grupos", "pix_motoristas.ativo"}
_LEITURA_TEXTO_ESTRITO = {"ciencia_dedicado.ativo"}
_LEITURA_ESTRITO = {"stokki.devolucao_cancelamento.ativo"}
# Folha None ou "" vale como AUSENTE (cai no padrao), como portal_cliente.cotacao.regras_de sempre fez.
# Nas demais chaves a folha None continua valendo desligado.
_VAZIO_E_AUSENTE = {"portal_cliente.cotacao.considerar_retorno", "portal_cliente.cotacao.abrir_chamado_no_aceite",
                    "portal_cliente.cotacao.visivel_cliente"}

# (grupo, rotulo, caminho, padrao, efeito_externo)  -- ordem = ordem da tela
_LINHAS = (
    (_G_MOT, "Rota ofertada aos motoristas", "api_motorista.rota_sem_aceite.ativo", False, "mensagem a motoristas"),
    (_G_MOT, "Rota ofertada: vale para todos", "api_motorista.rota_sem_aceite.todos", False, "mensagem a motoristas"),
    (_G_MOT, "Ponte app → Vuupt", "api_motorista.ponte_vuupt.ativo", False, "escreve na Vuupt"),
    (_G_MOT, "Ponte: vale para todos", "api_motorista.ponte_vuupt.todos", False, "escreve na Vuupt"),
    (_G_MOT, "Validação de fotos", "api_motorista.validacao_fotos.ativo", False, "motorista refaz a foto no app"),
    (_G_MOT, "Checklist de carregamento", "api_motorista.checklist_carregamento.ativo", False,
     "motorista não sai sem conferir"),
    (_G_MOT, "Chegada para carregamento obrigatória", "api_motorista.chegada_carregamento.trava", False,
     "motorista não inicia a rota sem informar a chegada"),
    (_G_MOT, "Cadastro por link", "cadastro_motorista_link.ativo", False,
     "cria agente e veículo na Vuupt e manda boas-vindas com PIN ao motorista"),
    (_G_MOT, "Escala do dia: envio real aos motoristas", "escala_motoristas.envio_real", False,
     "mensagem a motoristas"),
    (_G_MOT, "Atualização de cadastro", "atualizacao_motoristas.ativo", False, "mensagem a motoristas"),
    (_G_MOT, "Renomear grupos de WhatsApp dos motoristas", "atualizacao_motoristas.renomear_grupos", False,
     "renomeia de verdade os grupos de WhatsApp dos motoristas"),
    (_G_MOT, "PIX por link", "pix_motoristas.ativo", False,
     "abre página pública para o motorista pedir troca de PIX (a equipe aprova antes de valer)"),
    (_G_POR, "Alterar entrega", "portal_cliente.alteracao_entrega.ativo", False, "cliente altera pedido"),
    (_G_POR, "Status do pedido pelo núcleo", "portal_cliente.status_nucleo.ativo", False,
     "muda o status que o cliente vê no acompanhamento"),
    (_G_POR, "Acompanhamento lido do núcleo", "portal_cliente.fonte_nucleo.ativo", False,
     "o acompanhamento deixa de consultar a Vuupt e lê rotas, pedidos sem rota e histórico do nosso banco"),
    (_G_POR, "Endereço de entrega do XML", "portal_cliente.envios.endereco_entrega_ativo", False,
     "muda o endereço que vai à Stokki"),
    (_G_POR, "Bloqueio de área no envio", "portal_cliente.envios.bloqueio_area_ativo", True,
     "proteção: desligar deixa passar pedido fora da região"),
    (_G_POR, "Cotação: considerar retorno", "portal_cliente.cotacao.considerar_retorno", True,
     "muda o preço mostrado"),
    (_G_POR, "Cotação: abrir chamado no aceite", "portal_cliente.cotacao.abrir_chamado_no_aceite", True,
     "abre chamado e avisa a equipe por WhatsApp"),
    (_G_POR, "Calculadora de frete visível ao cliente", "portal_cliente.cotacao.visivel_cliente", False,
     "cliente passa a ver a cotação"),
    (_G_POR, "Ciência do dedicado fora do dia fixo", "ciencia_dedicado.ativo", False,
     "e-mail e WhatsApp a embarcadores (conforme a tela Notificações)"),
    (_G_POR, "Consulta de transportadora", "consulta_transportadora.ativo", False,
     "segura o pedido e avisa o embarcador por e-mail e WhatsApp"),
    (_G_GAL, "Estação informa a NF no portal", "estacao_impressao.informar_nf_portal.ativo", False,
     "informa a NF na Stokki"),
    (_G_GAL, "Estação anexa a etiqueta do portal na Stokki", "estacao_impressao.anexar_etiqueta_portal.ativo", False,
     "sobe a etiqueta na aba Documentos do pedido na Stokki"),
    (_G_GAL, "Devolução de estoque no cancelamento", "stokki.devolucao_cancelamento.ativo", False,
     "escreve na Stokki e avisa o galpão por WhatsApp"),
    (_G_GAL, "Retiradas", "retiradas.ativo", True, "mostra e fecha retiradas na Vuupt"),
    (_G_GAL, "Vigia da fila de impressão", "vigia_impressao.ativo", True, "e-mail interno e grupo de WhatsApp"),
    (_G_GAL, "Faltas no recebimento", "notificacao_faltas_recebimento.ativo", True,
     "e-mail ao embarcador (conferir destinatário e Notificações)"),
    (_G_GAL, "Leitura de lote e validade pela câmera", "wms.leitura_etiqueta.ativo", False,
     "envia a foto da etiqueta a um modelo de IA (custo por leitura)"),
    (_G_GAL, "Carregamento por bipagem", "expedicao.carregamento_bipado.ativo", False,
     "ao fechar o carregamento, pedido marcado como não carregado sai da rota na Vuupt"),
    (_G_GAL, "Documentação da rota", "documentacao_rota.ativo", True, "baixa documentos na Stokki"),
    (_G_FIN, "Pagamentos pontuais", "pagamentos_pontuais.ativo", False, "aviso em grupo de WhatsApp"),
    (_G_FIN, "Compras: aviso no WhatsApp", "compras.ativo", False, "aviso em grupo de WhatsApp"),
    (_G_FIN, "Compras: exigir aprovação", "compras.aprovacao_ativa", False, ""),
    (_G_FIN, "Remessa Itaú", "itau_remessa.ativo", False, "gera arquivo de pagamento"),
    (_G_FIN, "Dedicados para o financeiro", "financeiro.ativo", True, "e-mail interno"),
    (_G_AVI, "WhatsApp: chave geral", "whatsapp_notificacoes.ativo", False,
     "envios por WhatsApp (OpenWA) à equipe, a motoristas e a clientes"),
    (_G_AVI, "WhatsApp: avisar chamados", "whatsapp_notificacoes.avisar_chamados", True,
     "aviso em grupo interno de WhatsApp"),
    (_G_AVI, "Alerta de falha de rotina", "alertas_jobs.ativo", True, "e-mail interno"),
    (_G_AVI, "Aviso de execução", "notificacao_execucao.ativo", True, "e-mail interno"),
    (_G_AVI, "Canhoto reprovado espera a validação antes de ir ao cliente",
     "notificacao_entregas.validacao_canhoto.ativo", False,
     "muda o e-mail de entregue ao cliente: canhoto reprovado ou de baixa em grupo deixa de ir anexado"),
)


# O que o ponto de leitura realmente faz (a tela mostra no lugar do rotulo)
_DESCRICOES = {
    "api_motorista.rota_sem_aceite.ativo":
        "Libera o botão Ofertar para motoristas no planejamento: aviso no grupo Rotas FRESHLOG e mensagem particular em etapas.",
    "escala_motoristas.envio_real":
        "Botão Avisar motoristas do planejamento. Ligada, o WhatsApp vai para o telefone de cada motorista com rota no dia e de quem confirmou presença e ficou sem rota. Desligada, é teste: tudo vai só para o número de teste do config (sem número de teste, nada sai).",
    "api_motorista.rota_sem_aceite.todos":
        "Desligada, só motoristas da ponte (agentes) recebem a oferta de rota; ligada, todos com login ativo.",
    "api_motorista.ponte_vuupt.ativo":
        "O app próprio opera a rota da Vuupt e a ponte repete na Vuupt aceite, deslocamento, chegada e conclusão.",
    "api_motorista.ponte_vuupt.todos":
        "Desligada, só os motoristas listados em agentes operam a rota pelo app; ligada, todos.",
    "api_motorista.validacao_fotos.ativo":
        "Confere nitidez e NF das fotos de canhoto e pedágio no ato; foto reprovada faz o motorista refazer no app.",
    "api_motorista.checklist_carregamento.ativo":
        "Exige o checklist de carregamento (foto do baú) antes de iniciar a rota; só para os pilotos, ou todos se a lista de pilotos estiver vazia.",
    "api_motorista.chegada_carregamento.trava":
        "No app dos motoristas, a rota operada pelo app só pode ser iniciada depois do botão \"Cheguei para carregar\". Desligada, o botão aparece e registra, mas não trava. Só ligue com todos os motoristas na versão do app que tem o botão.",
    "cadastro_motorista_link.ativo":
        "Página pública de cadastro de motorista por link e o processamento do cadastro pelo timer: cria o agente e o veículo na Vuupt, grava na tabela de motoristas, avisa o grupo e manda as boas-vindas com o PIN.",
    "atualizacao_motoristas.ativo":
        "Página pública de atualização de cadastro, pelo link enviado ao motorista.",
    "atualizacao_motoristas.renomear_grupos":
        "Permite renomear os grupos de WhatsApp dos motoristas; só renomeia de verdade com o WhatsApp ligado e sem destino de teste, senão fica só na prévia.",
    "pix_motoristas.ativo":
        "Página pública de troca de chave PIX pelo motorista (vira pedido pendente para a equipe aprovar). Ligar só abre a página; não manda mensagem.",
    "portal_cliente.alteracao_entrega.ativo":
        "Libera o cliente a alterar data e endereço do pedido pelo portal; clientes em piloto_cnpjs têm acesso mesmo desligada.",
    "portal_cliente.status_nucleo.ativo":
        "Acompanhamento do cliente: Em rota = o carro saiu do galpão, Próxima entrega = o motorista está indo para aquele cliente, e o pedido em rota que ainda não saiu aparece como Aguardando saída (some o Programado). Desligada, o status segue o da Vuupt. O e-mail das 07h e o aviso Em rota usam os mesmos nomes do portal; o resumo das 20h não muda.",
    "portal_cliente.fonte_nucleo.ativo":
        "Acompanhamento do cliente lê rotas, pedidos aguardando saída e o histórico de 30 dias do nosso banco (núcleo) em vez de consultar a Vuupt ao vivo. Pedido que o núcleo não tem aberto deixa de aparecer como Aguardando saída, e a tentativa 'Não coletado' passa a aparecer como insucesso. Desligada, lê da Vuupt. O aviso Em rota segue a mesma fonte do portal; o e-mail das 07h e o resumo das 20h não mudam.",
    "portal_cliente.envios.endereco_entrega_ativo":
        "Na prévia do envio por XML o cliente pode trocar o endereço de entrega; o escolhido entra como grupo <entrega> no XML que vai à Stokki.",
    "portal_cliente.envios.bloqueio_area_ativo":
        "Segura no envio o pedido de destino fora de SP ou longe do centro (área não atendida). Desligada, passa tudo.",
    "portal_cliente.cotacao.considerar_retorno":
        "Cotação e roteirização do dedicado: o km cobrado inclui a volta ao galpão (galpão, entregas, galpão).",
    "portal_cliente.cotacao.abrir_chamado_no_aceite":
        "Quando o cliente aceita a proposta, abre um chamado no atendimento e avisa a equipe por WhatsApp para programar a coleta.",
    "portal_cliente.cotacao.visivel_cliente":
        "Mostra a calculadora de frete a todos os clientes; desligada, só a equipe e os CNPJs liberados (cliente teste) veem.",
    "ciencia_dedicado.ativo":
        "Pede ciência ao embarcador dos pedidos dedicados fora do dia fixo (abre, lembra e encerra); o envio de cada aviso segue a tela Notificações. Ligada, o aviso único antigo de fora do dia fixo deixa de sair.",
    "estacao_impressao.informar_nf_portal.ativo":
        "A Estação de Impressão informa na Stokki a NF (XML anexado no portal) dos pedidos em Aguardando faturamento; falha vira e-mail para a equipe.",
    "estacao_impressao.anexar_etiqueta_portal.ativo":
        "A Estação de Impressão sobe na aba Documentos do pedido na Stokki a etiqueta (PDF) que o cliente anexou no portal. Vale só para os CNPJs do config (padrão: Fabenne); falha vira e-mail para a equipe.",
    "wms.leitura_etiqueta.ativo":
        "Na Conferir Recebimento do galpão, o operador fotografa a etiqueta e a tela preenche lote e validade para ele conferir. Só age com anthropic.api_key no config.",
    "stokki.devolucao_cancelamento.ativo":
        "Pedido cancelado depois da separação tem o saldo do endereço Virtual devolvido na Stokki, e o galpão é avisado por WhatsApp.",
    "retiradas.ativo":
        "Retiradas no galpão: o serviço [RETIRADA] é acompanhado e aparece no planejamento e na expedição. Só age com agent_id e customer_id no config.",
    "vigia_impressao.ativo":
        "Vigia a Estação de Impressão: avisa por e-mail e no grupo ALERTAS FRESH quando pedido faturado ou em espera fica parado além do limite.",
    "notificacao_faltas_recebimento.ativo":
        "Ao encerrar um recebimento com divergência, manda o relatório de faltas ao embarcador (e-mail; a tela Notificações e o destino de teste valem por cima).",
    "expedicao.carregamento_bipado.ativo":
        "Mostra o botão Carregar no app do galpão: o carregador escolhe a rota e bipa a etiqueta de cada caixa que sobe no caminhão. Ao fechar, o pedido marcado como não carregado sai da rota na Vuupt. A Torre e o planejamento passam a mostrar o selo do carregamento em cada rota.",
    "documentacao_rota.ativo":
        "Prepara em segundo plano o romaneio da rota (e baixa na Stokki os documentos que faltam) assim que a rota é criada ou muda.",
    "pagamentos_pontuais.ativo":
        "Pagamento pontual lançado no painel avisa o grupo FINANCEIRO + LOGÍSTICA por WhatsApp; desligada, o aviso fica só simulado.",
    "compras.ativo":
        "Compra pedida no painel avisa o grupo de compras por WhatsApp; desligada, o aviso fica só simulado.",
    "compras.aprovacao_ativa":
        "Compra nova entra aguardando aprovação de quem pode aprovar; desligada, entra direto como pendente.",
    "itau_remessa.ativo":
        "Libera a tela de remessa Itaú (só nível total): gera o arquivo de pagamento e lê o retorno. Exige os dados da conta pagadora no config.",
    "financeiro.ativo":
        "E-mail da quinzena (dias 1 e 16) ao financeiro com os pedidos dedicados; desligada, a rotina só roda em modo teste.",
    "whatsapp_notificacoes.ativo":
        "Chave geral dos envios por WhatsApp pelo OpenWA: grupos da equipe, motoristas e clientes. Desligada, esses envios não saem (os canais de motoristas e clientes têm chaves próprias por cima). A Central de atendimento e o aviso de rotas aos motoristas, que usam a Evolution, não passam por esta chave.",
    "whatsapp_notificacoes.avisar_chamados":
        "Chamado do portal que passa a depender da equipe avisa o grupo de atendimento por WhatsApp (precisa da chave geral ligada e do grupo no config).",
    "alertas_jobs.ativo":
        "Rotina do systemd que falha manda e-mail de alerta (e aviso no grupo ALERTAS FRESH, se o WhatsApp estiver ligado).",
    "notificacao_execucao.ativo":
        "E-mail de resumo ao fim de cada rotina do agente (etapas, duração e erros).",
    "consulta_transportadora.ativo":
        "Pedido com transportadora fora do cadastro fica parado até o embarcador informar como ela atende; avisa e lembra por e-mail e WhatsApp.",
    "notificacao_entregas.validacao_canhoto.ativo":
        "E-mail de entregue ao cliente: canhoto reprovado (pela IA ou pela equipe) ou de baixa em grupo ainda sem conferência deixa de ir anexado; o e-mail sai na hora dizendo que o canhoto está em validação e o pedido fica pendente até o canhoto ser aprovado na página Canhotos, quando vai em outro e-mail. Sem foto depois da espera, o e-mail diz que o canhoto ainda não está disponível e também fica pendente. Canhoto manual passa a ir anexado já no primeiro e-mail. Só ligue com a equipe revisando a página Canhotos todo dia: senão o cliente fica sem o canhoto. Desligar depois de ligada segura os canhotos que já estavam pendentes: o cliente que leu que receberia o canhoto em outro e-mail fica sem ele até a chave voltar.",
}


def _montar_catalogo() -> dict:
    catalogo = {}
    for grupo, rotulo, caminho, padrao, efeito in _LINHAS:
        leitura = ("texto" if caminho in _LEITURA_TEXTO
                   else "texto_estrito" if caminho in _LEITURA_TEXTO_ESTRITO
                   else "estrito" if caminho in _LEITURA_ESTRITO else "bool")
        catalogo[caminho] = {
            "grupo": grupo, "rotulo": rotulo, "descricao": _DESCRICOES.get(caminho, rotulo), "padrao": padrao,
            "efeito_externo": efeito, "confirma_ligar": bool(efeito),
            "confirma_desligar": caminho in _CONFIRMA_DESLIGAR, "leitura": leitura,
            "efeito_desligar": _EFEITO_DESLIGAR.get(caminho, ""),
        }
    return catalogo


CATALOGO = _montar_catalogo()

_VALORES_VERDADEIROS = {"SIM", "S", "TRUE", "VERDADEIRO", "1", "YES"}
_FALTA = object()
# Cache por processo. As duas variaveis sao SEMPRE trocadas inteiras (nunca alteradas por campo),
# entao uma thread nunca enxerga o cache pela metade.
_leitura = (None, 0.0, {})    # (banco, valido ate, {caminho: ligado}) da ultima consulta, com sucesso ou erro
_ultimo_bom = None            # (banco, {caminho: ligado}) da ultima consulta COM SUCESSO; limpar_cache nao mexe
_avisou_ignorar = False


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _texto_verdadeiro(valor) -> bool:
    s = unicodedata.normalize("NFKD", str(valor or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).upper().strip()
    return s in _VALORES_VERDADEIROS


def _interpretar(valor, leitura: str) -> bool:
    if leitura == "texto":
        return _texto_verdadeiro(valor)
    if leitura == "estrito":
        return valor is True
    if leitura == "texto_estrito":
        if isinstance(valor, str):
            return valor.strip().lower() in ("true", "sim", "1")
        return valor is True
    return bool(valor)


def _valor_no_config(config, caminho: str):
    atual = config
    for parte in caminho.split("."):
        if not isinstance(atual, dict) or parte not in atual:
            return _FALTA
        atual = atual[parte]
    if caminho in _VAZIO_E_AUSENTE and (atual is None or atual == ""):
        return _FALTA
    return atual   # folha None (YAML "ativo:" vazio) = desligado, como em todo ponto de leitura


def limpar_cache() -> None:
    """Forca reler na proxima chamada. Nao apaga o ultimo valor lido com sucesso (fallback de erro)."""
    global _leitura
    _leitura = (None, 0.0, {})


def _ler_banco() -> dict:
    """Arquivo ou tabela ausente e leitura boa e vazia; qualquer outro erro sobe."""
    if not DB_PATH.exists():
        return {}
    try:
        uri = DB_PATH.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
            return {c: bool(l) for c, l in conn.execute("SELECT caminho, ligado FROM chaves_sistema")}
    except sqlite3.Error as exc:
        if "no such table" in str(exc):
            return {}
        raise


def _registros_da_tela() -> dict:
    """{caminho: ligado(bool)} do banco, em modo somente leitura e com cache."""
    global _leitura, _ultimo_bom, _avisou_ignorar
    if os.environ.get("CHAVES_SISTEMA_IGNORAR_TELA") == "1":
        if not _avisou_ignorar:
            _avisou_ignorar = True
            logger.warning("chaves_sistema: CHAVES_SISTEMA_IGNORAR_TELA=1 ativa, a tela esta sendo ignorada")
        return {}
    chave = str(DB_PATH)
    lida = _leitura
    if lida[0] == chave and time.monotonic() < lida[1]:
        return lida[2]
    try:
        dados = _ler_banco()
        _ultimo_bom = (chave, dados)
    except (sqlite3.Error, OSError) as exc:
        ultimo = _ultimo_bom
        dados = ultimo[1] if ultimo and ultimo[0] == chave else {}
        logger.warning("chaves_sistema: erro lendo o banco, vale %s (%s)",
                       "o ultimo valor lido da tela" if dados else "o config", exc)
    _leitura = (chave, time.monotonic() + CACHE_SEGUNDOS, dados)   # validade contada DEPOIS da leitura
    return dados


def ligado(config, caminho: str) -> bool:
    item = CATALOGO[caminho]   # KeyError = caminho fora do catalogo
    registro = _registros_da_tela().get(caminho)
    if registro is not None:
        return registro
    valor = _valor_no_config(config, caminho)
    if valor is _FALTA:
        return item["padrao"]
    return _interpretar(valor, item["leitura"])


def _garantir_tabelas(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chaves_sistema ("
        "caminho TEXT PRIMARY KEY, ligado INTEGER NOT NULL, por TEXT, em TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chaves_sistema_historico ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, caminho TEXT, de TEXT, para TEXT, por TEXT, em TEXT)")


def conectar(db_path=None) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(db_path) if db_path else DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    _garantir_tabelas(conn)
    conn.commit()
    return conn


def _nome_estado(valor) -> str:
    return "config" if valor is None else ("ligado" if valor else "desligado")


def _atual(conn, caminho: str):
    linha = conn.execute("SELECT ligado FROM chaves_sistema WHERE caminho=?", (caminho,)).fetchone()
    return None if linha is None else bool(linha[0])


def _registrar(conn, caminho: str, de, para, por: str, em: str) -> None:
    conn.execute("INSERT INTO chaves_sistema_historico(caminho, de, para, por, em) VALUES (?,?,?,?,?)",
                 (caminho, _nome_estado(de), _nome_estado(para), por, em))


def definir(conn, caminho: str, ligado: bool, por: str) -> None:
    if caminho not in CATALOGO:
        raise KeyError(caminho)
    anterior = _atual(conn, caminho)
    if anterior is not None and anterior == bool(ligado):
        return
    em = _agora()
    conn.execute(
        "INSERT INTO chaves_sistema(caminho, ligado, por, em) VALUES (?,?,?,?) "
        "ON CONFLICT(caminho) DO UPDATE SET ligado=excluded.ligado, por=excluded.por, em=excluded.em",
        (caminho, 1 if ligado else 0, por, em))
    _registrar(conn, caminho, anterior, bool(ligado), por, em)
    conn.commit()
    limpar_cache()


def seguir_config(conn, caminho: str, por: str) -> None:
    if caminho not in CATALOGO:
        raise KeyError(caminho)
    anterior = _atual(conn, caminho)
    if anterior is None:
        return
    conn.execute("DELETE FROM chaves_sistema WHERE caminho=?", (caminho,))
    _registrar(conn, caminho, anterior, None, por, _agora())
    conn.commit()
    limpar_cache()


def _tem_lista_piloto(secao) -> bool:
    return isinstance(secao, dict) and any(
        (str(k).startswith("pilot") or k == "agentes") and isinstance(v, (list, tuple)) and len(v) > 0
        for k, v in secao.items())


def _tem_destino_teste(secao) -> bool:
    return isinstance(secao, dict) and any(
        str(k).startswith("forcar_destino") and isinstance(v, str) and v.strip()
        for k, v in secao.items())


def estado(conn, config) -> list:
    registros = {r[0]: (bool(r[1]), r[2], r[3])
                 for r in conn.execute("SELECT caminho, ligado, por, em FROM chaves_sistema")}
    itens = []
    for caminho, item in CATALOGO.items():
        valor = _valor_no_config(config, caminho)
        valor_config = None if valor is _FALTA else _interpretar(valor, item["leitura"])
        if caminho in registros:
            efetivo, por, em = registros[caminho]
            origem = "tela"
        else:
            por = em = None
            efetivo = item["padrao"] if valor_config is None else valor_config
            origem = "padrao" if valor_config is None else "config"
        mae = _valor_no_config(config, caminho.rsplit(".", 1)[0]) if "." in caminho else _FALTA
        mae = None if mae is _FALTA else mae
        itens.append({
            "caminho": caminho, "grupo": item["grupo"], "rotulo": item["rotulo"],
            "descricao": item["descricao"], "efeito_externo": item["efeito_externo"],
            "confirma_ligar": item["confirma_ligar"], "confirma_desligar": item["confirma_desligar"],
            "efeito_desligar": item["efeito_desligar"],
            "ligado": efetivo, "origem": origem, "por": por, "em": em,
            "valor_config": valor_config,
            "diverge": origem == "tela" and valor_config is not None and valor_config != efetivo,
            "piloto": _tem_lista_piloto(mae),
            # na chave da escala o numero de teste so vale com ela desligada (ligada = envio real)
            "destino_teste": _tem_destino_teste(mae) and not (caminho == "escala_motoristas.envio_real" and efetivo),
        })
    return itens


def historico(conn, limite: int = 50) -> list:
    linhas = conn.execute(
        "SELECT caminho, de, para, por, em FROM chaves_sistema_historico ORDER BY id DESC LIMIT ?",
        (limite,)).fetchall()
    return [{"caminho": c, "rotulo": CATALOGO[c]["rotulo"] if c in CATALOGO else c,
             "de": d, "para": p, "por": por, "em": em} for c, d, p, por, em in linhas]


def _chave_yaml(raiz: Path, secao: str, campo: str) -> bool:
    """chaves.yaml (raiz, versionado, sem segredo). Ausente = desligado; ilegivel = desligado, com aviso.
    bool(), como expedir_pedidos.reentrega_automatica_ligada e finalizar_rotas_entregues."""
    try:
        import yaml
        with open(Path(raiz) / "chaves.yaml", encoding="utf-8") as f:
            dados = yaml.safe_load(f) or {}
        return bool((dados.get(secao) or {}).get(campo))
    except FileNotFoundError:
        return False
    except Exception as exc:
        logger.warning("chaves_sistema: chaves.yaml ilegivel, valor tratado como desligado (%s)", exc)
        return False


def consulta(config, raiz=None) -> list:
    """Grupo so de consulta: de onde o sistema le (nao se troca pela tela). Mostra o que o codigo
    decide: fonte desconhecida cai pra Vuupt (nucleo.pool.fonte_pool, expedir_pedidos.fonte_resultado)."""
    raiz = Path(raiz) if raiz else _RAIZ
    config = config if isinstance(config, dict) else {}
    nomes = {"vuupt": "Vuupt", "nucleo": "Núcleo", "freshhub": "Freshhub", "stokki": "Stokki"}

    def fonte(secao, campo, validas):
        v = (config.get(secao) or {}).get(campo) if isinstance(config.get(secao), dict) else None
        v = str(v).strip().lower() if v else "vuupt"
        return nomes[v if v in validas else "vuupt"]

    def onoff(valor):
        return "Ligado" if valor else "Desligado"

    return [
        {"rotulo": "Pool do planejamento",
         "valor": fonte("planejamento", "fonte_pool", ("vuupt", "nucleo", "freshhub", "stokki"))},
        {"rotulo": "Resultado da expedição", "valor": fonte("expedicao", "fonte_resultado", ("vuupt", "nucleo"))},
        {"rotulo": "Reentrega automática",
         "valor": onoff(_chave_yaml(raiz, "expedicao", "reentrega_automatica"))},
        {"rotulo": "Fechar rota do app não iniciada",
         "valor": onoff(_chave_yaml(raiz, "finalizar_rotas_entregues", "fechar_app_nao_iniciada"))},
    ]
