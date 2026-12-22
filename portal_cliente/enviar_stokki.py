# -*- coding: utf-8 -*-
"""
portal_cliente/enviar_stokki.py

Worker da fila da máscara de envio de pedidos (pedido do Hugo, 08/09/2026):
pega os XMLs NA_FILA em portal_envios, agrupa por embarcador, aplica a
regra de transformação do XML do cliente e cria os pedidos na Stokki pelo
MESMO wizard de importação que o importador por e-mail usa
(agente_importacao_stokki/etapa3_importacao_stokki/importar_stokki.py --
importado daqui, não copiado, pra login/seletores viverem num lugar só).

Antes de abrir o navegador na Stokki, respeita a trava cooperativa
stokki/sessao_uso.py: se um agente do painel ou o importador estiver
usando a Stokki, ESPERA a vez (item 5 das decisões do Hugo). O cliente
vê o pedido como "Na fila" enquanto isso.

Resultado por XML:
  CRIADO     -- barra verde/resposta OK; tenta descobrir o PS-xxxxx
  DUPLICADO  -- "Chave da NFe já utilizada" (o pedido já existia)
  ERRO       -- recusa da Stokki (vai pra tela + e-mail na hora) ou falha
                técnica repetida 3x (antes disso volta pra fila)

Pedidos de PLANILHA (origem='planilha', pedido do Hugo em 09/09/2026) vão
por OUTRO caminho da Stokki, o wizard de importação por Excel
(inventory/outbound/create/excel, descoberto por sondagem read-only em
09/09): um xlsx SKU/Quantidade/Valor Unitário por pedido + os campos do
formulário (client_id, origin_id, po, destination_id, type_transport,
packaging, delivery, carrier_id, expedition_date) num POST multipart em
inventory/outbound/create/store. O destinatário precisa existir no
cadastro de endereços do cliente na Stokki: procuramos em
/address/search/{client_id}/Destination e, se não achar, cadastramos em
client/transport/address/store. Tudo pelo contexto do navegador logado
(page.context.request), sem clicar no wizard. NUNCA rodou contra a
Stokki real -- formatos de resposta são best-effort (ver executar_wizard_excel).

COMO RODAR:
    py -3 portal_cliente/enviar_stokki.py --loop            # serviço (VPS)
    py -3 portal_cliente/enviar_stokki.py --uma-vez         # um ciclo
    py -3 portal_cliente/enviar_stokki.py --uma-vez --simular   # sem tocar a Stokki
    py -3 portal_cliente/enviar_stokki.py --uma-vez --visivel   # navegador na tela
"""
import argparse
import hashlib
import html as html_mod
import json
import logging
import re
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
_AQUI = Path(__file__).parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import yaml

import anexos_pedido
import cancelamento as cm
import endereco_entrega
import transportadora_envio
import envio_pedidos as ep
import pedidos_dedicados
import retomada as rt
import trocas_nf as tq
from documentos_pedido import danfe_original
from email_utils import enviar_email, envelope_html
from stokki import sessao_uso
from stokki.auth import StokkiSession

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("portal_envios")

DONO_TRAVA = "portal-envios"
INTERVALO_LOOP_SEGUNDOS = 20
MAX_TENTATIVAS_TECNICAS = 3
PASTA_LOTES = ep.PASTA_XMLS / "_lotes"


def carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _cfg_portal(config: dict) -> dict:
    return config.get("portal_cliente", {}) or {}


# ── Importador (repo separado) ─────────────────────────────────────────────────

def _caminho_importador(config: dict) -> Path:
    cfg = _cfg_portal(config).get("caminho_importador")
    if cfg:
        return Path(cfg)
    for candidato in (_RAIZ.parent / "agente_importacao_stokki", Path("/opt/agente-importacao-stokki")):
        if candidato.is_dir():
            return candidato
    return _RAIZ.parent / "agente_importacao_stokki"


def carregar_importador(config: dict):
    """(wizard, processar_xml) do agente_importacao_stokki."""
    base = _caminho_importador(config)
    if not (base / "etapa3_importacao_stokki" / "importar_stokki.py").is_file():
        raise RuntimeError(f"Importador não encontrado em {base} -- ajuste portal_cliente.caminho_importador no config.yaml.")
    for sub in ("etapa2_processamento_xml", "etapa3_importacao_stokki"):
        p = str(base / sub)
        if p not in sys.path:
            sys.path.insert(0, p)
    import importar_stokki as wiz  # noqa: E402
    import processar_xml as px  # noqa: E402
    return wiz, px


def transformar_xml(regra: str, origem: Path, destino: Path, px, fluxo: str = "armazenagem", xd: dict | None = None) -> None:
    """Cross (25/10): um item só, o XD do embarcador (regra "cross" do
    importador), e a regra própria do embarcador não se aplica. Outros
    fluxos: a regra do embarcador, como antes."""
    if fluxo == "cross":
        if not (xd or {}).get("codigo_xd"):
            raise ValueError(f"XD não encontrado: {(xd or {}).get('erro_xd') or 'sem produto XD no catálogo'}")
        px.TRANSFORMACOES["cross"](origem, destino, codigo_xd=xd["codigo_xd"], nome_item=xd["nome_item"])
        return
    if regra in (None, "", "nenhuma"):
        shutil.copyfile(origem, destino)
        return
    fn = px.TRANSFORMACOES.get(regra)
    if fn is None:
        raise ValueError(f"Regra de XML '{regra}' não existe no importador (TRANSFORMACOES).")
    fn(origem, destino)


def aplicar_transportadora_no_lote(e: dict, destino: Path) -> None:
    """Transportadora escolhida pelo embarcador na prévia: troca o <transporta>
    do XML do lote (cópia), nunca o original do cliente. Sem escolha: nada."""
    transp = transportadora_envio.da_linha(e)
    if transp:
        destino.write_bytes(transportadora_envio.trocar_transporta_xml(destino.read_bytes(), transp["nome"], transp.get("cnpj") or ""))


def aplicar_entrega_no_lote(e: dict, destino: Path) -> None:
    """Endereço de entrega escolhido no envio (27/10): grupo <entrega> no XML
    do lote (cópia), nunca no original do cliente. Fiscal e nota: nada a fazer
    (a nota já traz o <entrega> dela)."""
    if e.get("endereco_entrega_origem") not in ("cliente", "ultima_entrega"):
        return
    end = json.loads(e.get("endereco_entrega_json") or "{}")
    destino.write_bytes(endereco_entrega.inserir_entrega_xml(destino.read_bytes(), end, end.get("documento") or "",
                                                             end.get("nome") or ""))


# ── Wizard da Stokki ───────────────────────────────────────────────────────────

def _credenciais(config: dict) -> tuple[str, str]:
    cfg = _cfg_portal(config).get("stokki") or {}
    if cfg.get("usuario") and cfg.get("senha"):
        usuario, senha = cfg["usuario"], cfg["senha"]
    else:
        # 05/10: conta da trava que o worker pegou (principal ou, com ela
        # ocupada, a provider -- stokki/contas.py).
        from stokki.contas import credenciais
        usuario, senha = credenciais(config, sessao_uso.conta_do_processo() or "principal")
    if not usuario or not senha:
        raise RuntimeError("Credenciais da Stokki ausentes (portal_cliente.stokki ou stokki no config.yaml).")
    return usuario, senha


def _codigo_da_resposta(resp: dict | None) -> str:
    """Tenta achar o id do pedido no corpo da resposta do /sale/xml/store
    (best-effort: /show/123 ou "id":123)."""
    corpo = (resp or {}).get("body") or ""
    m = re.search(r"/show/(\d+)", corpo) or re.search(r'"(?:id|order_id|sale_id)"\s*:\s*"?(\d+)', corpo)
    return f"PS-{m.group(1)}" if m else ""


def _buscar_codigos_na_listagem(page, numeros_nf: list[str], client_id: str = "") -> dict[str, str]:
    """Depois de criar, pergunta à listagem de pedidos (outbound/table)
    pelo número da NF pra descobrir o PS-xxxxx -- usa a sessão do próprio
    navegador (sem novo login). Best-effort. Filtra pelo embarcador: o
    número da NF se repete entre embarcadores."""
    from stokki import pedidos as stokki_pedidos

    class _Sessao:
        def get(self, url, params=None, headers=None):
            r = page.context.request.get(url, params=params or {}, headers=headers or {})

            class _R:
                status_code = r.status
                text = r.text()

                def raise_for_status(self):
                    if not r.ok:
                        raise RuntimeError(f"HTTP {r.status}")

                def json(self):
                    return r.json()
            return _R()

    achados: dict[str, str] = {}
    sessao = _Sessao()
    for nf in numeros_nf:
        try:
            dados = stokki_pedidos.listar_pedidos(sessao, status="", cliente=str(client_id or ""), busca=nf,
                                                  por_pagina=20, ordenar_coluna="1", ordenar_dir="desc")
        except Exception as e:
            logger.info(f"   (listagem por NF {nf} falhou: {e})")
            continue
        for linha in dados.get("aaData", []) or []:
            texto = " ".join(str(v) for v in (linha.values() if isinstance(linha, dict) else linha))
            if re.search(rf"(?<!\d){re.escape(nf)}(?!\d)", re.sub(r"<[^>]+>", " ", texto)):
                codigo = stokki_pedidos.extrair_codigo_ps_da_linha(linha)
                if codigo:
                    achados[nf] = codigo
                    break
    return achados


def executar_wizard(cfg: dict, usuario: str, senha: str, arquivos: list[Path], pasta_logs: Path, wiz,
                    headless: bool = True, nf_por_chave: dict[str, str] | None = None
                    ) -> tuple[list[dict], dict, dict[str, str]]:
    """Mesma sequência de importar_stokki.importar_pedidos, mas com os
    parâmetros vindos do banco (por embarcador) em vez do config.yaml do
    importador. Devolve (resultados por XML, respostas HTTP por chave,
    códigos PS por número de NF). nf_por_chave: os arquivos do lote se
    chamam <chave>.xml e a listagem da Stokki só acha pelo número da NF."""
    from playwright.sync_api import sync_playwright, Error as PlaywrightError

    pasta_logs.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    caminhos = [str(p) for p in arquivos]
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        try:
            context = browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                                     "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
            context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            wiz.instalar_captura_respostas(context)
            page = context.new_page()
            wiz.fazer_login(page, usuario, senha, modo_automatico=True)
            page.goto(cfg["url_importacao"], wait_until="networkidle")
            page.wait_for_timeout(1500)
            wiz.selecionar_valor_select(page, "#client_id", cfg["client_id"])
            wiz.selecionar_valor_select(page, "#warehouse_id", cfg["warehouse_id"], aguardar_opcoes=True)
            wiz.selecionar_valor_select(page, "#type_transport", cfg["tipo_transporte"])
            page.wait_for_timeout(500)
            wiz.selecionar_valor_select(page, "#packaging", cfg["embalagem"])
            page.wait_for_timeout(500)
            page.set_input_files("#input_drop_file", caminhos)
            page.wait_for_timeout(2000)
            page.get_by_role("link", name="Próximo").click()
            page.wait_for_selector("text=Arquivos anexados", timeout=30000)
            page.wait_for_timeout(1500)
            page.screenshot(path=str(pasta_logs / f"{ts}_arquivos.png"), full_page=True)
            try:
                page.get_by_role("button", name="Criar todos pedidos").click()
            except PlaywrightError:
                page.get_by_role("button", name="Criar pedido").first.click()
            wiz.aguardar_processamento_completo(page, esperado=len(caminhos))
            page.screenshot(path=str(pasta_logs / f"{ts}_final.png"), full_page=True)
            respostas = wiz.ler_respostas_capturadas(page)
            resultados = wiz.coletar_resultados(page, caminhos, respostas)
            nf_por_chave = nf_por_chave or {}
            criados_nf = [nf_por_chave[Path(r["arquivo"]).stem] for r in resultados
                          if r["criado"] and Path(r["arquivo"]).stem in nf_por_chave]
            codigos: dict[str, str] = {}
            if criados_nf:
                try:
                    codigos = _buscar_codigos_na_listagem(page, criados_nf, cfg["client_id"])
                except Exception as e:
                    logger.info(f"   (não consegui consultar a listagem pra achar os códigos: {e})")
        finally:
            browser.close()
    return resultados, respostas, codigos


# ── Wizard Excel da Stokki (pedidos de planilha) ───────────────────────────────

URL_BASE_STOKKI = "https://freshlog.stokki.com.br"
URL_STORE_EXCEL = f"{URL_BASE_STOKKI}/pt-br/administrator/inventory/outbound/create/store"
URL_BUSCA_DESTINO = f"{URL_BASE_STOKKI}/pt-br/address/search/{{client_id}}/Destination"
URL_CADASTRO_ENDERECO = f"{URL_BASE_STOKKI}/pt-br/administrator/client/transport/address/store"
URL_TABELA_ENDERECOS = f"{URL_BASE_STOKKI}/pt-br/administrator/client/transport/address/table"
_HEADERS_AJAX = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*; q=0.01"}


def _json_ou_none(resp):
    try:
        return resp.json()
    except Exception:
        return None


def _erros_da_resposta(resp) -> str:
    """Laravel devolve 422 {"message":..., "errors": {campo: [msgs]}}."""
    dados = _json_ou_none(resp)
    partes = []
    if isinstance(dados, dict):
        errs = dados.get("errors")
        if isinstance(errs, dict):
            for v in errs.values():
                partes.extend(v if isinstance(v, list) else [str(v)])
        elif isinstance(errs, list):
            partes.extend(str(v) for v in errs)
        if not partes and dados.get("message"):
            partes.append(str(dados["message"]))
    if not partes:
        texto = re.sub(r"<[^>]+>", " ", resp.text() or "")
        partes.append(f"HTTP {resp.status}: {' '.join(texto.split())[:200]}")
    return "; ".join(str(p) for p in partes)[:900]


def _achar_id(dados) -> str:
    """id num JSON de formato desconhecido: {id}, {data:{id}}, [{id}, ...]."""
    if isinstance(dados, dict):
        for k in ("id", "address_id", "destination_id"):
            if dados.get(k) not in (None, ""):
                return str(dados[k])
        for k in ("data", "address", "destination", "result"):
            if k in dados:
                achado = _achar_id(dados[k])
                if achado:
                    return achado
    elif isinstance(dados, list) and dados:
        return _achar_id(dados[0])
    return ""


def _numero_endereco(numero) -> str:
    """Número do endereço pra comparar: só letras e dígitos, em maiúsculas (' 276 ' = '276')."""
    return re.sub(r"[^0-9A-Z]", "", str(numero or "").upper())


def _cadastros_do_destinatario(page, client_id: str, termos: list[str], doc: str) -> list[dict] | None:
    """Cadastros de destino deste CPF/CNPJ no cliente da Stokki: [{id, cep, numero}].
    A busca por documento (address/search) devolve um só, o mais antigo, e o mesmo CPF pode
    ter vários endereços (PS-47368, 21/12/2026: 4 cadastros, 2 em SP e 2 no Guarujá). A
    tabela de endereços traz o cadastro inteiro nos data-* do botão Editar, mas busca por
    nome/e-mail, não por documento: procura por cada termo (e-mail, nome, primeiro nome --
    pessoa física que nós cadastramos fica com o nome partido em nome/sobrenome e não casa
    pelo nome inteiro) e fica só com as linhas do mesmo documento.
    None = a tabela não respondeu a nenhum termo."""
    cadastros: dict[str, dict] = {}
    respondeu = False
    for termo in dict.fromkeys(t.strip() for t in termos if t and t.strip()):
        params = {"draw": "1", "start": "0", "length": "100", "search[value]": "", "search[regex]": "false",
                  "order[0][column]": "0", "order[0][dir]": "asc",
                  "client": client_id, "type": "Destination", "type_account": "", "state": "", "input_search": termo}
        for i, col in enumerate(("name", "client", "type", "personality", "email", "city", "state", "country",
                                 "situation", "action")):
            params.update({f"columns[{i}][data]": col, f"columns[{i}][name]": "", f"columns[{i}][searchable]": "true",
                           f"columns[{i}][orderable]": "true" if col in ("name", "type", "personality", "email") else "false",
                           f"columns[{i}][search][value]": "", f"columns[{i}][search][regex]": "false"})
        try:
            r = page.context.request.get(URL_TABELA_ENDERECOS, params=params, headers=_HEADERS_AJAX, timeout=30000)
        except Exception as e:
            logger.warning(f"   tabela de endereços da Stokki falhou ({e})")
            continue
        dados = _json_ou_none(r) if r.ok else None
        if not isinstance(dados, dict):
            logger.warning(f"   tabela de endereços da Stokki não respondeu (HTTP {r.status})")
            continue
        respondeu = True
        for linha in dados.get("aaData") or []:
            attrs = {k: html_mod.unescape(v) for k, v in re.findall(r'data-([a-z_]+)="([^"]*)"', str((linha or {}).get("action") or ""))}
            if attrs.get("id") and ep._so_digitos(attrs.get("cpf") or attrs.get("cnpj")) == doc:
                cadastros[attrs["id"]] = {"id": attrs["id"], "cep": ep._so_digitos(attrs.get("zip")),
                                          "numero": _numero_endereco(attrs.get("number"))}
    return list(cadastros.values()) if respondeu else None


def _cadastro_no_endereco(cadastros: list[dict] | None, cep: str, numero: str) -> str:
    """id do cadastro mais novo com o mesmo CEP e número ('' se nenhum)."""
    ids = [int(c["id"]) for c in cadastros or [] if c["cep"] == cep and c["numero"] == numero and c["id"].isdigit()]
    return str(max(ids)) if ids else ""


def _resolver_destinatario(page, client_id: str, envio: dict, token_csrf: str) -> tuple[str, str]:
    """(destination_id, erro). Procura pelo CNPJ/CPF (com e sem pontuação); achado, usa o
    cadastro desse documento com o mesmo CEP + número da planilha, e sem nenhum assim
    cadastra o endereço da planilha (nunca altera o cadastro que existe). Planilha sem CEP
    ou número: fica o cadastro achado. Documento sem cadastro: cadastra.
    Nunca reaproveita cadastro de outro documento: filiais têm a mesma razão social e CNPJs
    diferentes, e a busca devolvia o cadastro (e o endereço) de outra loja (Vila Zaira, 14/12/2026)."""
    doc = ep._so_digitos(envio.get("destinatario_doc"))
    extra = {}
    try:
        extra = json.loads(envio.get("itens_json") or "{}").get("destinatario") or {}
    except Exception:
        pass
    nome = (envio.get("destinatario_nome") or "")[:120]
    cep = ep._so_digitos(envio.get("destinatario_cep"))
    numero = _numero_endereco(extra.get("destinatario_numero"))
    termos = [extra.get("destinatario_email") or "", nome, nome.split(" ", 1)[0]]
    achado = ""
    for busca in (ep.formatar_documento(doc), doc):
        if not busca:
            continue
        try:
            r = page.context.request.get(URL_BUSCA_DESTINO.format(client_id=client_id), params={"search": busca},
                                         headers=_HEADERS_AJAX, timeout=30000)
        except Exception as e:
            return "", f"busca de destinatário falhou: {e}"
        if r.ok:
            achado = _achar_id(_json_ou_none(r))
            if achado:
                break
    if achado:
        if len(cep) != 8 or not numero:
            logger.info(f"   destinatário {doc} encontrado na Stokki (id {achado}; planilha sem CEP/número pra conferir)")
            return achado, ""
        igual = _cadastro_no_endereco(_cadastros_do_destinatario(page, client_id, termos, doc), cep, numero)
        if igual:
            logger.info(f"   destinatário {doc} encontrado na Stokki (id {igual}, mesmo CEP e número da planilha)")
            return igual, ""
        logger.info(f"   destinatário {doc} tem cadastro na Stokki (id {achado}) em outro endereço -- "
                    f"cadastrando o da planilha (CEP {cep}, nº {numero})")
    partes_nome = nome.split(" ", 1)
    pj = len(doc) == 14
    uf = (envio.get("destinatario_uf") or "").upper()
    campos = {
        "_token": token_csrf, "client_id": client_id, "page": "create", "type_address": "Destination",
        "type_account_address": "company" if pj else "personal",
        "brand_name_address": nome, "company_name_address": nome if pj else "",
        "name_address": partes_nome[0] if not pj else "", "last_name_address": (partes_nome[1] if len(partes_nome) > 1 else "") if not pj else "",
        "cnpj_address": ep.formatar_documento(doc) if pj else "", "cpf_address": ep.formatar_documento(doc) if not pj else "",
        "state_registration_address": "", "telephone_address": envio.get("destinatario_telefone") or "",
        "email_address": extra.get("destinatario_email") or "",
        "zip_address": f"{cep[:5]}-{cep[5:]}" if len(cep) == 8 else cep,
        "street_address": extra.get("destinatario_logradouro") or (envio.get("destinatario_endereco") or "").split(",")[0],
        "number_address": extra.get("destinatario_numero") or "0",
        "complement_address": extra.get("destinatario_complemento") or "",
        "district_address": envio.get("destinatario_bairro") or "", "city_address": envio.get("destinatario_municipio") or "",
        "state_address": ep.NOMES_UF.get(uf, uf), "country_address": "Brasil", "latitude": "0", "longitude": "0",
    }
    try:
        r = page.context.request.post(URL_CADASTRO_ENDERECO, multipart=campos, headers=_HEADERS_AJAX, timeout=60000)
    except Exception as e:
        return "", f"cadastro do destinatário falhou: {e}"
    if not r.ok:
        return "", f"a Stokki recusou o cadastro do destinatário {nome}: {_erros_da_resposta(r)}"
    dest_id = _achar_id(_json_ou_none(r))
    if not dest_id and achado:
        # cadastrou sem devolver id e o documento já tinha outro cadastro: a busca por
        # documento devolveria o antigo, então acha o novo pelo endereço na tabela
        dest_id = _cadastro_no_endereco(_cadastros_do_destinatario(page, client_id, termos, doc), cep, numero)
    if not dest_id and not achado:
        # cadastrou mas não devolveu id reconhecível: procura de novo
        try:
            r2 = page.context.request.get(URL_BUSCA_DESTINO.format(client_id=client_id), params={"search": ep.formatar_documento(doc)},
                                          headers=_HEADERS_AJAX, timeout=30000)
            dest_id = _achar_id(_json_ou_none(r2)) if r2.ok else ""
        except Exception:
            dest_id = ""
    if not dest_id:
        return "", f"destinatário {nome} cadastrado na Stokki mas sem id na resposta ({(r.text() or '')[:160]})"
    logger.info(f"   destinatário {doc} cadastrado na Stokki (id {dest_id})")
    return dest_id, ""


def _escolher_transportadora(page, cfg: dict) -> str:
    """carrier_id é obrigatório no wizard Excel e o select é carregado por
    cliente: usa o configurado, senão a opção cujo texto casa com
    carrier_nome (config), senão a primeira."""
    if cfg.get("carrier_id"):
        return str(cfg["carrier_id"])
    opcoes = page.evaluate("() => Array.from(document.querySelectorAll('#carrier_id option')).map(o => [o.value, o.textContent.trim()])")
    opcoes = [(v, t) for v, t in opcoes if v]
    if not opcoes:
        return ""
    alvo = (cfg.get("carrier_nome") or "").strip().lower()
    if alvo:
        for v, t in opcoes:
            if alvo in t.lower():
                return v
    return opcoes[0][0]


def executar_wizard_excel(cfg: dict, usuario: str, senha: str, envios: list[dict], arquivos: dict[str, Path], pasta_logs: Path, wiz,
                          headless: bool = True) -> tuple[list[dict], dict, dict[str, str]]:
    """Cria na Stokki os pedidos de planilha. Devolve (resultados por chave
    [{arquivo, criado, erro}], respostas por chave {status, body}, códigos
    por chave) -- mesmo contrato de executar_wizard, com a chave sintética
    no lugar do nome do XML."""
    from playwright.sync_api import sync_playwright

    pasta_logs.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    resultados: list[dict] = []
    respostas: dict = {}
    codigos: dict[str, str] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        try:
            context = browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                                     "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
            context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            page = context.new_page()
            wiz.fazer_login(page, usuario, senha, modo_automatico=True)
            page.goto(cfg["url_importacao_excel"], wait_until="networkidle")
            page.wait_for_timeout(1500)
            token_csrf = page.evaluate("() => (document.querySelector('meta[name=csrf-token]') || {}).content || ''")
            if not token_csrf:
                token_csrf = page.evaluate("() => (document.querySelector('input[name=_token]') || {}).value || ''")
            wiz.selecionar_valor_select(page, "#client_id", cfg["client_id"])
            wiz.selecionar_valor_select(page, "#warehouse_id", cfg["warehouse_id"], aguardar_opcoes=True)
            wiz.selecionar_valor_select(page, "#type_transport", cfg["tipo_transporte"])
            page.wait_for_timeout(500)
            try:
                wiz.selecionar_valor_select(page, "#packaging", cfg["embalagem"])
            except Exception as e:
                logger.info(f"   (embalagem '{cfg['embalagem']}' não selecionável no wizard Excel: {e})")
            page.wait_for_timeout(500)
            carrier = _escolher_transportadora(page, cfg)
            page.screenshot(path=str(pasta_logs / f"{ts}_excel_form.png"), full_page=True)
            if not carrier:
                raise RuntimeError("O wizard Excel da Stokki exige transportadora (carrier_id) e o cliente não tem nenhuma cadastrada -- "
                                   "cadastre na Stokki ou informe portal_cliente.stokki_padrao.carrier_id.")
            opcoes_carrier = None   # lista do select, lida 1x se algum pedido tem transportadora escolhida na planilha
            for e in envios:
                chave = e["chave_nfe"]
                arquivo = arquivos[chave]
                carrier_pedido = carrier
                transp = transportadora_envio.da_linha(e)
                if transp:
                    if opcoes_carrier is None:
                        opcoes_carrier = page.evaluate("() => Array.from(document.querySelectorAll('#carrier_id option')).map(o => [o.value, o.textContent.trim()])")
                    carrier_pedido = transportadora_envio.casar_opcao_stokki(opcoes_carrier, transp)
                    if not carrier_pedido:
                        erro = (f'A transportadora "{transp["nome"]}" (coluna Transportadora da planilha) não está disponível '
                                "na Stokki para este embarcador -- peça à Fresh Log para liberá-la ou envie sem essa coluna.")
                        resultados.append({"arquivo": arquivo.name, "criado": False, "erro": erro})
                        respostas[chave] = {"status": 0, "body": erro}
                        continue
                dest_id, erro = _resolver_destinatario(page, cfg["client_id"], e, token_csrf)
                if not dest_id:
                    resultados.append({"arquivo": arquivo.name, "criado": False, "erro": erro})
                    respostas[chave] = {"status": 0, "body": erro}
                    continue
                data_exp = e.get("data_expedicao") or datetime.now().strftime("%Y-%m-%d")
                if data_exp < datetime.now().strftime("%Y-%m-%d"):
                    data_exp = datetime.now().strftime("%Y-%m-%d")
                campos = {
                    "_token": token_csrf, "position": "0", "motion": "sale", "client_id": cfg["client_id"],
                    "origin_id": cfg["warehouse_id"], "po": (e.get("referencia") or "")[:60], "destination_id": dest_id,
                    "type_transport": cfg["tipo_transporte"], "packaging": cfg["embalagem"], "delivery": cfg.get("prioridade") or "",
                    "carrier_id": carrier_pedido, "expedition_date": "/".join(reversed(data_exp.split("-"))), "check_declaration": "0",
                    "file_excel[]": {"name": arquivo.name,
                                     "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                     "buffer": arquivo.read_bytes()},
                }
                try:
                    r = page.context.request.post(URL_STORE_EXCEL, multipart=campos, headers=_HEADERS_AJAX, timeout=120000)
                except Exception as ex:
                    resultados.append({"arquivo": arquivo.name, "criado": False, "erro": f"falha ao enviar à Stokki: {ex}"})
                    respostas[chave] = {"status": 0, "body": str(ex)}
                    continue
                corpo = r.text() or ""
                respostas[chave] = {"status": r.status, "body": corpo[:4000]}
                if r.ok:
                    resultados.append({"arquivo": arquivo.name, "criado": True, "erro": ""})
                    codigo = _codigo_da_resposta(respostas[chave])
                    if codigo:
                        codigos[chave] = codigo
                    logger.info(f"   pedido {e.get('referencia')} criado (HTTP {r.status})")
                else:
                    resultados.append({"arquivo": arquivo.name, "criado": False, "erro": _erros_da_resposta(r)})
                    logger.info(f"   pedido {e.get('referencia')} recusado (HTTP {r.status}): {resultados[-1]['erro'][:200]}")
            criados = [e for e in envios if codigos.get(e["chave_nfe"]) is None and respostas.get(e["chave_nfe"], {}).get("status", 0) in range(200, 300)]
            if criados:
                try:
                    achados = _buscar_codigos_na_listagem(page, [x["referencia"] for x in criados if x.get("referencia")],
                                                          cfg["client_id"])
                    for x in criados:
                        if achados.get(x.get("referencia")):
                            codigos[x["chave_nfe"]] = achados[x["referencia"]]
                except Exception as ex:
                    logger.info(f"   (não consegui consultar a listagem pra achar os códigos: {ex})")
            page.screenshot(path=str(pasta_logs / f"{ts}_excel_final.png"), full_page=True)
        finally:
            browser.close()
    return resultados, respostas, codigos


# ── Processamento de um lote (um embarcador) ───────────────────────────────────

def _id_do_codigo(codigo: str | None) -> int | None:
    """"PS-42584" -> 42584. Reentrega ("PS-36327-R1") não é o pedido novo."""
    m = re.fullmatch(r"PS-(\d+)", (codigo or "").strip())
    return int(m.group(1)) if m else None


def _enfileirar_troca(conn, cfg: dict, envio: dict, codigo: str | None) -> None:
    """Pedido Cross existe na Stokki (criado agora ou duplicado): a NF dele
    ainda é a do XML convertido -- fila de troca (trocas_nf.py)."""
    linha_id = tq.enfileirar(conn, cnpj_embarcador=cfg["cnpj"], client_id=cfg["client_id"], numero_nf=envio["numero_nf"],
                             chave_nfe=envio["chave_nfe"], caminho_xml_original=envio["xml_path"], origem="portal",
                             envio_id=envio["id"], id_stokki=_id_do_codigo(codigo), codigo_pedido=codigo)
    # A linha é única por chave: pode já existir (importador por e-mail, outro
    # envio) e até estar FEITA. O envio mostra o estado real dela.
    linha = dict(conn.execute("SELECT * FROM trocas_nf_pendentes WHERE id = ?", (linha_id,)).fetchone())
    tq.espelhar_em_portal_envios(conn, {**linha, "envio_id": envio["id"]})


def _e_duplicado(erro: str) -> bool:
    e = (erro or "").lower()
    return "já utilizada" in e or "ja utilizada" in e


def _marcar(conn, envio_id: int, **campos) -> None:
    campos["atualizado_em"] = ep._agora()
    sets = ", ".join(f"{k} = ?" for k in campos)
    conn.execute(f"UPDATE portal_envios SET {sets} WHERE id = ?", (*campos.values(), envio_id))


def _gravar_codigo(conn, envio_id: int, codigo: str | None, **campos) -> None:
    """Grava o PS do envio e, se ele foi liberado como dedicado antes de ter
    codigo (Hugo, 23/09), vincula a marca em pedidos_dedicados -- vale tanto
    pro codigo que a Stokki devolve na criacao quanto pro achado depois na
    reconciliacao. Nao faz commit."""
    _marcar(conn, envio_id, codigo_pedido=codigo, **campos)
    if not codigo:
        return
    try:
        pedidos_dedicados.vincular_codigo(conn, envio_id, codigo)
    except Exception as ex:
        logger.warning(f"nao vinculou dedicado do envio {envio_id}: {ex}")
    # Documentos anexados no portal passam a valer pro romaneio com o PS (11/11)
    try:
        anexos_pedido.registrar_no_romaneio(conn, envio_id)
    except Exception as ex:
        logger.warning(f"nao registrou os anexos do envio {envio_id}: {ex}")


def _falha_tecnica(conn, envios: list[dict], erro: str) -> list[dict]:
    """Volta pra fila (até MAX_TENTATIVAS_TECNICAS), depois vira ERRO.
    Devolve os que viraram ERRO (pra e-mail)."""
    definitivos = []
    for e in envios:
        tentativas = int(e.get("tentativas") or 0) + 1
        if tentativas >= MAX_TENTATIVAS_TECNICAS:
            _marcar(conn, e["id"], status=ep.STATUS_ERRO, tentativas=tentativas,
                    erro=f"Falha ao enviar à Stokki ({tentativas}x): {erro}"[:900])
            definitivos.append({**e, "erro": erro})
        else:
            _marcar(conn, e["id"], status=ep.STATUS_NA_FILA, tentativas=tentativas,
                    erro=f"Tentativa {tentativas} falhou, vai tentar de novo: {erro}"[:900])
    conn.commit()
    return definitivos


def processar_lote(conn, cnpj: str, envios: list[dict], config: dict, simular: bool = False, headless: bool = True) -> dict:
    cfg = ep.config_stokki_cliente(conn, cnpj, config)
    resumo = {"cliente": cfg["nome"], "criados": 0, "duplicados": 0, "erros": 0, "adiados": 0}
    if not cfg["envio_ativo"]:
        logger.info(f"[{cfg['nome']}] envio desativado em portal_clientes_envio -- {len(envios)} XML(s) ficam na fila.")
        resumo["adiados"] = len(envios)
        return resumo
    if not cfg["client_id"]:
        for e in envios:
            _marcar(conn, e["id"], status=ep.STATUS_ERRO, erro="Embarcador sem client_id da Stokki (interno.stkkc_id) -- cadastre e reenvie.")
        conn.commit()
        _avisar_erros(config, cfg, envios, "Embarcador sem client_id da Stokki (interno.stkkc_id).")
        resumo["erros"] = len(envios)
        return resumo

    ids = [e["id"] for e in envios]
    conn.execute(f"UPDATE portal_envios SET status = ?, enviado_stokki_em = ?, atualizado_em = ? WHERE id IN ({','.join('?' * len(ids))})",
                 (ep.STATUS_ENVIANDO, ep._agora(), ep._agora(), *ids))
    conn.commit()

    pasta_lote = PASTA_LOTES / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{cfg['cnpj']}"
    pasta_lote.mkdir(parents=True, exist_ok=True)
    arquivos: list[Path] = []              # XMLs prontos pro wizard de NF-e
    arquivos_plan: dict[str, Path] = {}    # chave -> xlsx da Stokki (pedidos de planilha)
    prontos: list[dict] = []
    prontos_xml: list[dict] = []
    prontos_plan: list[dict] = []
    try:
        wiz = px = None
        if not simular:
            wiz, px = carregar_importador(config)
        xd = None
        if any(e.get("fluxo") == "cross" for e in envios):
            from nucleo.fluxo_embarcador import fluxos_do_embarcador
            xd = fluxos_do_embarcador(conn, cnpj=cnpj)
        for e in envios:
            planilha = (e.get("origem") or ep.ORIGEM_XML) == ep.ORIGEM_PLANILHA
            try:
                if planilha:
                    itens = (json.loads(e.get("itens_json") or "{}") or {}).get("itens") or []
                    if not itens:
                        raise ValueError("pedido de planilha sem itens")
                    destino = pasta_lote / f"{e['chave_nfe']}.xlsx"
                    destino.write_bytes(ep.xlsx_pedido_stokki(itens))
                    arquivos_plan[e["chave_nfe"]] = destino
                    prontos_plan.append(e)
                else:
                    destino = pasta_lote / f"{e['chave_nfe']}.xml"
                    if simular:
                        shutil.copyfile(ep.caminho_xml(e), destino)
                    else:
                        transformar_xml(cfg["regra_xml"], ep.caminho_xml(e), destino, px,
                                        fluxo=e.get("fluxo") or "armazenagem", xd=xd)
                    aplicar_transportadora_no_lote(e, destino)
                    aplicar_entrega_no_lote(e, destino)
                    arquivos.append(destino)
                    prontos_xml.append(e)
                prontos.append(e)
            except Exception as ex:
                o_que = "o arquivo do pedido" if planilha else f"o XML ({cfg['regra_xml']})"
                logger.warning(f"[{cfg['nome']}] {ep.rotulo_envio(e)}: falha ao preparar {o_que} ({ex})")
                _marcar(conn, e["id"], status=ep.STATUS_ERRO, erro=f"Falha ao preparar {o_que}: {ex}"[:900])
                conn.commit()
                _avisar_erros(config, cfg, [{**e, "erro": str(ex)}], "O pedido não pôde ser preparado pra Stokki.")
                resumo["erros"] += 1
        if not prontos:
            return resumo

        if simular:
            logger.info(f"[{cfg['nome']}] SIMULAÇÃO: {len(prontos_xml)} XML(s) e {len(prontos_plan)} pedido(s) de planilha "
                        f"marcados como criados sem tocar a Stokki.")
            resultados = [{"arquivo": p.name, "criado": True, "erro": ""} for p in arquivos]
            resultados += [{"arquivo": p.name, "criado": True, "erro": ""} for p in arquivos_plan.values()]
            respostas, codigos = {}, {}
        else:
            # 05/10 (Hugo): fila da Stokki, até 2h (antes:
            # portal_cliente.espera_stokki_minutos, 45).
            espera = sessao_uso.ESPERA_MAXIMA_SEGUNDOS
            if not sessao_uso.adquirir(DONO_TRAVA, ttl_segundos=30 * 60, esperar_segundos=espera, alternativa=True):
                ocupante = sessao_uso.em_uso()
                logger.warning(f"[{cfg['nome']}] Stokki ocupada por '{ocupante}' há mais de {espera // 60} min -- lote volta pra fila.")
                conn.execute(f"UPDATE portal_envios SET status = ?, atualizado_em = ? WHERE id IN ({','.join('?' * len(prontos))})",
                             (ep.STATUS_NA_FILA, ep._agora(), *[e["id"] for e in prontos]))
                conn.commit()
                resumo["adiados"] = len(prontos)
                return resumo
            try:
                usuario, senha = _credenciais(config)
                resultados, respostas, codigos = [], {}, {}
                if arquivos:
                    logger.info(f"[{cfg['nome']}] enviando {len(arquivos)} XML(s) à Stokki (client_id={cfg['client_id']}, regra={cfg['regra_xml']})...")
                    r1, resp1, cod1 = executar_wizard(cfg, usuario, senha, arquivos, pasta_lote, wiz, headless=headless,
                                                      nf_por_chave={e["chave_nfe"]: str(e["numero_nf"])
                                                                    for e in prontos_xml if e.get("numero_nf")})
                    resultados += r1
                    respostas.update(resp1)
                    codigos.update(cod1)
                if prontos_plan:
                    logger.info(f"[{cfg['nome']}] enviando {len(prontos_plan)} pedido(s) de planilha à Stokki (wizard Excel, client_id={cfg['client_id']})...")
                    r2, resp2, cod2 = executar_wizard_excel(cfg, usuario, senha, prontos_plan, arquivos_plan, pasta_lote, wiz, headless=headless)
                    resultados += r2
                    respostas.update(resp2)
                    codigos.update(cod2)
            finally:
                sessao_uso.liberar(DONO_TRAVA)

        por_chave = {Path(r["arquivo"]).stem: r for r in resultados}
        erros_definitivos = []
        for e in prontos:
            r = por_chave.get(e["chave_nfe"])
            resposta = respostas.get(e["chave_nfe"])
            resposta_txt = (resposta or {}).get("body") if resposta else None
            if r is None:
                _falha_tecnica(conn, [e], "a Stokki não devolveu resultado pra esse arquivo")
                resumo["erros"] += 1
                continue
            if r["criado"]:
                codigo = (codigos.get(e["numero_nf"]) if e.get("numero_nf") else None) or codigos.get(e["chave_nfe"]) \
                    or _codigo_da_resposta(resposta) or None
                _gravar_codigo(conn, e["id"], codigo, status=ep.STATUS_CRIADO, erro=None, resposta_stokki=resposta_txt,
                               criado_stokki_em=ep._agora())
                resumo["criados"] += 1
                if codigo and e.get("agendamento_data") and not e.get("agendamento_pendente"):
                    ep.registrar_agendamento_pedido(conn, {**e, "codigo_pedido": codigo})
                if e.get("fluxo") == "cross" and not simular:
                    _enfileirar_troca(conn, cfg, e, codigo)
            elif _e_duplicado(r["erro"]):
                _marcar(conn, e["id"], status=ep.STATUS_DUPLICADO, erro=r["erro"][:900], resposta_stokki=resposta_txt,
                        criado_stokki_em=ep._agora())
                resumo["duplicados"] += 1
                if e.get("fluxo") == "cross" and not simular:
                    _enfileirar_troca(conn, cfg, e, None)
            else:
                _marcar(conn, e["id"], status=ep.STATUS_ERRO, erro=(r["erro"] or "recusado pela Stokki")[:900],
                        resposta_stokki=resposta_txt, tentativas=int(e.get("tentativas") or 0) + 1)
                erros_definitivos.append({**e, "erro": r["erro"]})
                resumo["erros"] += 1
        conn.commit()
        if erros_definitivos:
            _avisar_erros(config, cfg, erros_definitivos, "A Stokki recusou o(s) pedido(s) abaixo.")
        logger.info(f"[{cfg['nome']}] lote concluído: {resumo}")
        return resumo
    except Exception as ex:
        logger.error(f"[{cfg['nome']}] falha técnica no lote: {ex}\n{traceback.format_exc()}")
        pendentes = [e for e in prontos] or envios
        definitivos = _falha_tecnica(conn, pendentes, f"{type(ex).__name__}: {ex}")
        if definitivos:
            _avisar_erros(config, cfg, definitivos, "Não conseguimos enviar o(s) pedido(s) abaixo à Stokki depois de 3 tentativas.")
        resumo["erros"] += len(definitivos)
        resumo["adiados"] += len(pendentes) - len(definitivos)
        return resumo


# ── E-mail de erro (item 5: erro na tela E por e-mail) ─────────────────────────

def _avisar_erros(config: dict, cfg: dict, envios: list[dict], cabecalho: str) -> None:
    if not envios:
        return
    email_cfg = config.get("email", {}) or {}
    destinos = list(cfg.get("emails") or [])
    atendimento = email_cfg.get("email_atendimento") or email_cfg.get("email_responsavel")
    cc = [atendimento] if atendimento and atendimento not in destinos else []
    if not destinos and not cc:
        logger.warning(f"[{cfg['nome']}] sem e-mail cadastrado -- erro só na tela.")
        return
    url = (_cfg_portal(config).get("url_base") or "https://app.freshhub.com.br/cliente").rstrip("/")
    linhas = "".join(
        f"<tr><td style='padding:6px 10px;border-bottom:1px solid #E5E7EB'><b>{ep.rotulo_envio(e)}</b></td>"
        f"<td style='padding:6px 10px;border-bottom:1px solid #E5E7EB'>{e.get('destinatario_nome') or ''}</td>"
        f"<td style='padding:6px 10px;border-bottom:1px solid #E5E7EB;color:#B91C1C'>{(e.get('erro') or '')[:300]}</td></tr>"
        for e in envios)
    corpo = envelope_html(
        f"<p>Olá, <strong>{cfg['nome']}</strong>.</p><p>{cabecalho}</p>"
        f"<table style='border-collapse:collapse;font-size:13px;width:100%'>"
        f"<tr><th align='left' style='padding:6px 10px'>Nota</th><th align='left' style='padding:6px 10px'>Destinatário</th>"
        f"<th align='left' style='padding:6px 10px'>Motivo</th></tr>{linhas}</table>"
        f"<p style='margin-top:20px'>Você pode corrigir e reenviar pelo portal: <a href='{url}/?aba=envios'>{url}</a>. "
        f"Se precisar de ajuda, responda este e-mail.</p>",
        rodape="Fresh Log · Portal do cliente · envio de pedidos", cor_acento="#EF4444")
    ok = enviar_email(destinos or cc, f"Fresh Log · Pedido(s) não criado(s) na Stokki ({len(envios)})", corpo, email_cfg,
                      cc=cc if destinos else None)
    logger.info(f"[{cfg['nome']}] e-mail de erro {'enviado' if ok else 'FALHOU'} pra {destinos or cc}")


# ── Conciliação: descobrir o PS-xxxxx depois ───────────────────────────────────

def _codigo_em_documentos(conn, envio: dict) -> str | None:
    """Pedido do envio olhando as DANFEs já processadas.

    O número da NF NÃO é único: ele se repete entre embarcadores (no banco
    de 08/26, 7 de 1209 NFs apontam pra mais de um pedido -- a 245699 pra
    11). documentos_processados não guarda o emitente, só
    cnpj_contraparte, que é o DESTINATÁRIO da NF (ver
    documentos_pedido/fingerprint_documentos.py) -- serve de desempate,
    mas não dá pra exigir: 23% das linhas de NF têm contraparte vazia.
    Então: desempata pelo destinatário quando ele resolve, aceita a NF
    sozinha quando ela aponta pra um pedido só, e desiste quando fica
    ambígua (aí a busca em pedidos_historico, que filtra por embarcador,
    ainda pode responder; senão o próximo ciclo tenta de novo)."""
    linhas = conn.execute(
        "SELECT DISTINCT codigo_pedido, "
        "REPLACE(REPLACE(REPLACE(COALESCE(cnpj_contraparte,''),'.',''),'/',''),'-','') AS dest "
        "FROM documentos_processados WHERE tipo = 'Nota Fiscal' AND status = 'ENVIADO' AND numero_nf = ? "
        "AND COALESCE(codigo_pedido,'') != ''", (envio["numero_nf"],)).fetchall()
    if not linhas:
        return None
    dest = re.sub(r"\D", "", envio.get("destinatario_doc") or "")
    candidatos = {r["codigo_pedido"] for r in linhas if dest and r["dest"] == dest}
    if not candidatos:
        # Contraparte preenchida e diferente do destinatario = outro pedido
        # (PS-39753, 24/11); so vale a linha com contraparte vazia.
        candidatos = {r["codigo_pedido"] for r in linhas if not (dest and r["dest"])}
    if len(candidatos) == 1:
        return candidatos.pop()
    logger.warning(f"envio {envio['id']}: NF {envio['numero_nf']} aponta pra {len(candidatos)} pedidos "
                   f"({', '.join(sorted(candidatos))}) e o destinatário não desempata -- deixando sem código")
    return None


INTERVALO_BUSCA_STOKKI_SEGUNDOS = 10 * 60
MAX_BUSCAS_STOKKI_POR_CICLO = 10
DIAS_BUSCA_STOKKI = 7
_ultima_busca_stokki: dict[int, float] = {}


def _codigos_na_stokki(conn, config: dict, envios: list[dict], localizar=None, fabrica_sessao=None,
                       agora: float | None = None) -> dict[int, str]:
    """PS direto da listagem da Stokki (NF + embarcador) pros envios que a
    criação não conseguiu identificar -- antes o código só vinha depois,
    quando a DANFE do pedido passava pelo fluxo de documentos (Hugo, 29/10).
    O worker roda a cada 20 s: cada envio é consultado no máximo a cada 10
    min, até 10 por ciclo, e só com a trava da sessão livre (sem fila).
    Envio com mais de 7 dias fica fora: o pedido sumiu da listagem
    (cancelado na Stokki, duplicado de setembro) e nunca vai aparecer."""
    agora = time.monotonic() if agora is None else agora
    desde = (datetime.now() - timedelta(days=DIAS_BUSCA_STOKKI)).strftime("%Y-%m-%d %H:%M:%S")
    vencidos = [e for e in envios if (e.get("criado_em") or "") >= desde
                and agora - _ultima_busca_stokki.get(e["id"], float("-inf")) >= INTERVALO_BUSCA_STOKKI_SEGUNDOS]
    vencidos = vencidos[:MAX_BUSCAS_STOKKI_POR_CICLO]
    if not vencidos or not sessao_uso.adquirir(DONO_TRAVA, ttl_segundos=5 * 60, esperar_segundos=0, alternativa=True):
        return {}
    if localizar is None:
        from stokki.trocar_nf import localizar_pedido_por_nf as localizar
    achados: dict[int, str] = {}
    try:
        sessao = (fabrica_sessao or (lambda: StokkiSession(config)))()
        for e in vencidos:
            _ultima_busca_stokki[e["id"]] = agora
            try:
                client_id = ep.config_stokki_cliente(conn, e["cnpj_embarcador"], config)["client_id"]
                achado = localizar(sessao, e["numero_nf"], client_id) if client_id else None
            except Exception as ex:  # noqa: BLE001 -- um envio ruim não para os outros
                logger.info(f"envio {e['id']}: busca do PS na Stokki falhou ({ex})")
                continue
            if achado and achado.get("codigo"):
                achados[e["id"]] = achado["codigo"]
    except Exception as ex:  # noqa: BLE001 -- Stokki fora: fica pros documentos e pro próximo ciclo
        logger.info(f"busca de PS na Stokki indisponível ({ex})")
    finally:
        sessao_uso.liberar(DONO_TRAVA)
    return achados


def reconciliar_codigos(conn, config: dict | None = None, localizar=None, fabrica_sessao=None) -> int:
    """Pedidos criados sem código: pergunta à Stokki pela NF + embarcador
    (com config); se ela não responder, procura pelo número da NF nas
    tabelas que o pipeline já alimenta (documentos_processados,
    pedidos_historico). Com o código em mãos, o agendamento informado no
    portal entra em agendamentos_pedido."""
    rows = conn.execute("SELECT * FROM portal_envios WHERE status IN ('CRIADO','DUPLICADO') AND codigo_pedido IS NULL "
                        "AND numero_nf IS NOT NULL AND numero_nf != ''").fetchall()
    na_stokki = _codigos_na_stokki(conn, config, [dict(r) for r in rows], localizar, fabrica_sessao) if config and rows else {}
    achados = 0
    for r in rows:
        e = dict(r)
        codigo = na_stokki.get(e["id"])
        if not codigo:
            try:
                codigo = _codigo_em_documentos(conn, e)
            except Exception:
                pass
        if not codigo:
            try:
                emb = re.sub(r"\D", "", e["cnpj_embarcador"])
                h = conn.execute("SELECT id_pedido FROM pedidos_historico WHERE numero_nfe = ? "
                                 "AND REPLACE(REPLACE(REPLACE(COALESCE(cliente_cnpj,''),'.',''),'/',''),'-','') = ? "
                                 "ORDER BY atualizado_em DESC LIMIT 1", (e["numero_nf"], emb)).fetchone()
                if h and h["id_pedido"]:
                    codigo = h["id_pedido"] if str(h["id_pedido"]).upper().startswith("PS-") else f"PS-{h['id_pedido']}"
            except Exception:
                pass
        if codigo:
            _gravar_codigo(conn, e["id"], codigo)
            conn.commit()
            achados += 1
            if e.get("agendamento_data") and not e.get("agendamento_pendente") and not e.get("agendamento_aplicado_em"):
                ep.registrar_agendamento_pedido(conn, {**e, "codigo_pedido": codigo})
    return achados


# ── Cancelamentos pedidos pelo cliente (06/10) ────────────────────────────────

def _avisar_operacao(conn, config: dict, envio: dict, motivo: str, erro: str, acao: str = "cancelamento") -> None:
    try:
        envio = {**envio, "nome_embarcador": ep.config_stokki_cliente(conn, envio["cnpj_embarcador"], config)["nome"]}
    except Exception:  # noqa: BLE001 -- sem nome, o aviso sai com o CNPJ
        pass
    cm.avisar_operacao(config, envio, motivo, erro, acao=acao)


def resetar_orfaos(conn, avisar=None) -> None:
    """ENVIANDO órfão (worker caiu no meio) volta pra fila depois de 30 min.
    CANCELANDO órfão (Stokki ocupada por mais de 30 min ou worker parado)
    volta pra CRIADO (ou pra EM_ESPERA_CLIENTE, se veio de um Em espera) e
    AVISA a operação -- a solicitação continua PENDENTE (revisão 07/10: sem
    aviso o pedido ficava no limbo de novo). RETOMANDO órfão volta pra
    EM_ESPERA_CLIENTE e avisa: o cliente pode retomar de novo."""
    conn.execute("UPDATE portal_envios SET status = 'NA_FILA', atualizado_em = datetime('now','localtime') "
                 "WHERE status = 'ENVIANDO' AND atualizado_em < datetime('now','localtime','-30 minutes')")
    orfaos = [dict(r) for r in conn.execute(
        "SELECT * FROM portal_envios WHERE status = ? AND atualizado_em < datetime('now','localtime','-30 minutes')",
        (ep.STATUS_CANCELANDO,))]
    for e in orfaos:
        conn.execute("UPDATE portal_envios SET status = ?, atualizado_em = datetime('now','localtime') "
                     "WHERE id = ? AND status = ?", (cm.status_ao_devolver(conn, e["id"]), e["id"], ep.STATUS_CANCELANDO))
    orfaos_retomada = [dict(r) for r in conn.execute(
        "SELECT * FROM portal_envios WHERE status = ? AND atualizado_em < datetime('now','localtime','-30 minutes')",
        (ep.STATUS_RETOMANDO,))]
    for e in orfaos_retomada:
        conn.execute("UPDATE portal_envios SET status = ?, atualizado_em = datetime('now','localtime') "
                     "WHERE id = ? AND status = ?", (ep.STATUS_EM_ESPERA_CLIENTE, e["id"], ep.STATUS_RETOMANDO))
    conn.commit()
    for e in orfaos:
        logger.warning(f"{ep.rotulo_envio(e)}: cancelamento não executado em 30 min -- volta pra operação.")
        if avisar:
            try:
                avisar(e, "cancelamento não executado em 30 min (Stokki ocupada ou worker parado)", "")
            except Exception as ex:  # noqa: BLE001
                logger.warning(f"aviso do órfão {e['id']} falhou: {ex}")
    for e in orfaos_retomada:
        logger.warning(f"{ep.rotulo_envio(e)}: retomada não concluída em 30 min -- volta pra espera.")
        if avisar:
            try:
                avisar(e, "retomada não concluída em 30 min (worker parado)", "", acao="retomada")
            except Exception as ex:  # noqa: BLE001
                logger.warning(f"aviso do órfão de retomada {e['id']} falhou: {ex}")


def processar_cancelamentos_do_ciclo(conn, config: dict, simular: bool = False) -> dict:
    """Cancela na Vuupt e na Stokki o que o cliente pediu (status CANCELANDO),
    dentro da trava da Stokki. Sem CANCELANDO não abre sessão nenhuma; a
    sessão da Stokki só é aberta no primeiro cancelamento que chega nela."""
    vazio = {"cancelados": 0, "operacao": 0, "falhas": 0}
    n = conn.execute("SELECT COUNT(*) FROM portal_envios WHERE status = ?", (ep.STATUS_CANCELANDO,)).fetchone()[0]
    if not n:
        return vazio
    if simular:
        logger.info(f"SIMULAÇÃO: {n} cancelamento(s) ficam como estão.")
        return vazio
    if not sessao_uso.adquirir(DONO_TRAVA, ttl_segundos=10 * 60, esperar_segundos=60, alternativa=True):
        logger.info(f"Stokki ocupada por '{sessao_uso.em_uso()}' -- {n} cancelamento(s) esperam o próximo ciclo.")
        return vazio
    try:
        token = (config.get("vuupt_api") or {}).get("token", "")
        sessao_cache: dict = {}

        def _sessao():
            if "s" not in sessao_cache:
                sessao_cache["s"] = StokkiSession(config)
            return sessao_cache["s"]

        def cancelar_vuupt(service_id):
            # id sintetico (pedido sem servico na Vuupt, fonte stokki): cancela no nucleo, sem Vuupt
            from roteirizacao.cancelar_servico import cancelar_servico_completo
            return cancelar_servico_completo(token, service_id, motivo_sem_servico="cancelado pelo cliente no portal")

        def cancelar_stokki(id_stokki, motivo):
            from stokki.cancelar import cancelar_pedido
            return cancelar_pedido(_sessao(), id_stokki, motivo)

        def buscar_vuupt(codigo):
            from vuupt_client import VuuptClient
            return VuuptClient(token).buscar_servico_por_code(codigo)

        def avisar(envio, motivo, erro):
            _avisar_operacao(conn, config, envio, motivo, erro)

        return cm.processar_cancelamentos(conn, config, cancelar_vuupt, cancelar_stokki, avisar, buscar_vuupt=buscar_vuupt)
    finally:
        sessao_uso.liberar(DONO_TRAVA)


def processar_cancelamentos_painel_do_ciclo(conn, config: dict, simular: bool = False) -> dict:
    """Fila do "Cancelar Stokki" da tela /pedidos do painel (stokki/fila_cancelamento.py). Sem nada
    na fila não abre sessão; Stokki ocupada = espera o próximo ciclo (a fila não tem prazo)."""
    from stokki import fila_cancelamento as fc
    vazio = {"ok": 0, "erro": 0, "de_novo": 0}
    n = fc.pendentes(conn)
    if not n:
        return vazio
    if simular:
        logger.info(f"SIMULAÇÃO: {n} cancelamento(s) do painel ficam na fila.")
        return vazio
    conta = sessao_uso.adquirir(DONO_TRAVA, ttl_segundos=10 * 60, esperar_segundos=60, alternativa=True)
    if not conta:
        logger.info(f"Stokki ocupada por '{sessao_uso.em_uso()}' -- {n} cancelamento(s) do painel esperam o próximo ciclo.")
        return vazio
    try:
        import tratativas
        from stokki import devolucao_estoque
        from stokki.cancelar import cancelar_pedido
        return fc.processar(
            conn, StokkiSession(config, conta=conta), cancelar=cancelar_pedido,
            registrar_evento=tratativas.registrar_evento,
            registrar_devolucao=lambda id_stokki, ja_estava: devolucao_estoque.registrar(
                id_stokki, "pedidos", config, ja_estava=ja_estava))
    finally:
        sessao_uso.liberar(DONO_TRAVA)


def processar_reenvios_painel_do_ciclo(conn, config: dict, simular: bool = False) -> dict:
    """Fila do Reenvio da tela /pedidos (stokki/fila_reenvio.py): reenvios que chegaram com a Stokki ocupada.
    Sem nada na fila não abre sessão; Stokki ocupada = espera o próximo ciclo."""
    from stokki import fila_reenvio as fr
    vazio = {"ok": 0, "erro": 0, "de_novo": 0}
    n = fr.pendentes(conn)
    if not n:
        return vazio
    if simular:
        logger.info(f"SIMULAÇÃO: {n} reenvio(s) do painel ficam na fila.")
        return vazio
    conta = sessao_uso.adquirir(DONO_TRAVA, ttl_segundos=10 * 60, esperar_segundos=60, alternativa=True)
    if not conta:
        logger.info(f"Stokki ocupada por '{sessao_uso.em_uso()}' -- {n} reenvio(s) do painel esperam o próximo ciclo.")
        return vazio
    try:
        pasta = str(_RAIZ / "painel_agentes")
        if pasta not in sys.path:
            sys.path.append(pasta)   # no fim: não deixa painel_agentes.py ganhar do pacote
        import acoes_pedidos
        import tratativas
        sessao = StokkiSession(config, conta=conta)
        return fr.processar(
            conn, registrar_evento=tratativas.registrar_evento,
            reenviar=lambda service_id, motivo, usuario: acoes_pedidos.reenviar(
                service_id, motivo, usuario, stokki=lambda codigo: acoes_pedidos.situacao_na_sessao(sessao, codigo)))
    finally:
        sessao_uso.liberar(DONO_TRAVA)


def processar_retomadas_do_ciclo(conn, config: dict, simular: bool = False) -> dict:
    """Retoma o que o cliente pediu (status RETOMANDO): data na Vuupt e fecha a
    pausa. NÃO usa a Stokki, então não pega a trava de sessão."""
    vazio = {"retomados": 0, "falhas": 0}
    n = conn.execute("SELECT COUNT(*) FROM portal_envios WHERE status = ?", (ep.STATUS_RETOMANDO,)).fetchone()[0]
    if not n:
        return vazio
    if simular:
        logger.info(f"SIMULAÇÃO: {n} retomada(s) ficam como estão.")
        return vazio
    token = (config.get("vuupt_api") or {}).get("token", "")

    def aplicar_data_vuupt(service_id, dia, ini, fim):
        from solicitacoes_execucao import reagendar_servico_vuupt
        return reagendar_servico_vuupt(token, service_id, dia, ini, fim)

    def proxima_data(servico):
        # dia fixo da região a partir de amanhã; sem regra = None (não mexe na Vuupt)
        from datetime import date
        from nucleo import pool
        from roteirizacao.regioes_dia_fixo import proxima_data_valida, regra_dia_fixo_do_servico
        if pool.eh_sem_servico(servico["vuupt_service_id"]):
            # pedido sem servico na Vuupt (fonte stokki): o endereco vem do nucleo, nunca da Vuupt
            from nucleo import pedidos as nucleo_pedidos
            linha = nucleo_pedidos.buscar_pedido(servico["codigo"])
            if not linha or linha["vuupt_service_id"] is not None:
                raise RuntimeError(f"pedido {servico['codigo']} sem servico nao encontrado no nucleo "
                                   f"(ou ganhou servico agora): tente de novo")
            s = pool.pedido_para_servico(linha)
        else:
            from vuupt_client import VuuptClient
            s = VuuptClient(token).buscar_servico_por_id(servico["vuupt_service_id"])
        if not s:  # não achou/falhou: NÃO é "sem dia fixo" -- a retomada falha e volta pra espera
            raise RuntimeError(f"Vuupt não devolveu o serviço {servico['vuupt_service_id']}")
        regra = regra_dia_fixo_do_servico(s)
        return proxima_data_valida(regra, date.today()) if regra else None

    def avisar(envio, motivo, erro):
        _avisar_operacao(conn, config, envio, motivo, erro, acao="retomada")

    return rt.processar_retomadas(conn, config, aplicar_data_vuupt, proxima_data, avisar)


def _nome_embarcador_stokki(conn, cliente_id) -> str:
    """Nome do embarcador pelo id dele na Stokki (interno.stkkc_id). Sem achar (ou com erro): #stkkc-<id>."""
    try:
        cid = int(cliente_id or 0)
    except (TypeError, ValueError):
        cid = 0
    if not cid:
        return "embarcador não identificado"
    try:
        row = conn.execute("SELECT apelido, nome_remetente FROM interno WHERE stkkc_id = ? LIMIT 1", (cid,)).fetchone()
        nome = (row[0] or row[1]) if row else None
        return str(nome).strip() if nome and str(nome).strip() else f"#stkkc-{cid}"
    except Exception:  # noqa: BLE001 -- sem nome, o aviso sai com o id
        return f"#stkkc-{cid}"


def _qtd_log(v) -> str:
    try:
        return f"{float(v):g}".replace(".", ",")
    except (TypeError, ValueError):
        return str(v)


EQUIPE_DEVOLUCAO = "Estoque"   # quem guarda a caixa devolvida (não há equipe "Galpão" no login)


def _criar_demanda_devolucao(id_stokki: int, embarcador: str, itens: list, caminho=None) -> None:
    """Demanda pra equipe do Estoque guardar a caixa que a devolução tirou do Virtual (Hugo, 04/12).
    Idempotente por pedido + itens (a retomada do mesmo aviso não duplica; itens novos de uma parcial geram
    outra). Best-effort: nunca levanta, a devolução e o aviso seguem."""
    try:
        pasta = str(_RAIZ / "painel_agentes")
        if pasta not in sys.path:
            sys.path.append(pasta)   # no fim: não deixa painel_agentes.py ganhar do pacote
        import demandas
        chave = "|".join(sorted(f"{i.get('sku')}@{i.get('destino')}={i.get('movido')}" for i in itens))
        ref = f"{id_stokki}:{hashlib.sha1(chave.encode('utf-8')).hexdigest()[:8]}"
        linhas = [f"{i.get('sku')} {i.get('nome') or ''}: {_qtd_log(i.get('movido'))} -> {i.get('destino')}" for i in itens]
        conn = demandas.conectar(caminho)
        try:
            equipe = conn.execute("SELECT id FROM demandas_equipes WHERE lower(nome) = lower(?)",
                                  (EQUIPE_DEVOLUCAO,)).fetchone()
            if not equipe:
                raise RuntimeError(f"equipe {EQUIPE_DEVOLUCAO} não existe em demandas_equipes")
            demandas.criar_de_sistema(
                conn, titulo=f"Guardar caixa devolvida — PS-{id_stokki} · {embarcador}"[:demandas.TITULO_MAX],
                equipe_id=equipe["id"], origem="devolucao_estoque", origem_ref=ref, usuario="sistema",
                autor="Devolução de estoque", pedido_codigo=f"PS-{id_stokki}",
                descricao="Pedido cancelado: o saldo saiu do Virtual. Guardar de volta em:\n" + "\n".join(linhas))
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 -- a demanda não derruba a devolução
        logger.warning(f"devolução PS-{id_stokki}: demanda pro Estoque não criada: {e}")


def _avisar_devolucao_galpao(conn, config: dict, id_stokki: int, cliente_id, itens: list) -> bool:
    """Aviso ao grupo PEDIDOS CANCELADOS: onde guardar a caixa devolvida. Sem o grupo no config, ou com o
    teto/janela do WhatsApp barrando, a devolucao ja aconteceu: o PS e os enderecos vao pro log pra equipe
    guardar por ele. Levanta so quando o envio falhou de fato (o executor deixa os movimentos sem 'avisado'
    e a proxima passada avisa de novo); desligado por falta do id do grupo nao levanta (nao ha o que reenviar).
    Com o id preenchido, "desligado" (WhatsApp desligado no geral) conta como falha."""
    import notificar_whatsapp
    embarcador = _nome_embarcador_stokki(conn, cliente_id)
    situacao = notificar_whatsapp.avisar_devolucao_galpao(id_stokki, embarcador, itens, config)
    if situacao in ("enviado", "modo_teste"):
        return True
    if situacao == "desligado" and ((config or {}).get("whatsapp_notificacoes") or {}).get("grupo_cancelados_id"):
        situacao = "falhou"   # grupo configurado, mas o WhatsApp está desligado no geral: ninguém avisou o galpão
    onde = "; ".join(f"{i.get('sku')} {i.get('movido')} -> {i.get('destino')}" for i in itens)
    logger.warning(f"devolução PS-{id_stokki} ({embarcador}): aviso ao galpão {situacao}; guardar a caixa em: {onde}")
    if situacao in ("falhou", "nao_enviado", "desligado"):
        # devolução FEITA não avisa a operação e o status é final: a equipe recebe a lista pra avisar o galpão
        # (sem o id do grupo, "desligado" também cai aqui: só o log não chega a ninguém, PS-45266 em 01/12)
        trechos = [f"{i.get('sku')} {i.get('nome') or ''}: {_qtd_log(i.get('movido'))} -> {i.get('destino')}" for i in itens]
        _avisar_devolucao_operacao(config, id_stokki, embarcador,
                                   " | ".join([f"aviso ao galpao nao saiu ({situacao}): avisar a equipe para guardar"] + trechos))
        if situacao != "desligado":   # sem grupo configurado não há o que reenviar: não levanta
            raise RuntimeError(f"aviso ao galpão {situacao}")
    return True


def _avisar_devolucao_operacao(config: dict, id_stokki: int, embarcador: str, motivo: str) -> None:
    """Devolução de estoque que falhou, ficou parcial ou caiu em dúvida: e-mail ao atendimento + WhatsApp
    no grupo do atendimento. Best-effort: nunca levanta (a devolução e o ciclo seguem)."""
    esc = lambda v: html_mod.escape(str(v or ""))  # noqa: E731
    try:
        email_cfg = (config or {}).get("email", {}) or {}
        destino = email_cfg.get("email_atendimento") or email_cfg.get("email_responsavel")
        if destino:
            partes = [p.strip() for p in str(motivo or "").split(" | ") if p.strip()]
            lista = "<ul>" + "".join(f"<li>{esc(p)}</li>" for p in partes) + "</ul>" if len(partes) > 1 else ""
            html = envelope_html(
                f"<p>A devolução de estoque do pedido cancelado <b>PS-{esc(id_stokki)}</b> · {esc(embarcador)} "
                f"não terminou sozinha e <b>precisa de conferência</b>.</p>"
                + (f"<p>Situação:</p>{lista}" if lista else f"<p>Situação: <b>{esc(motivo)}</b></p>")
                + "<p>Antes de qualquer nova devolução, confira na Stokki o saldo no endereço Virtual e as "
                  "movimentações do produto, para não mover o mesmo saldo duas vezes.</p>",
                rodape="Fresh Log · Stokki · devolução de estoque", cor_acento="#F5A623")
            enviar_email([destino], f"[Stokki] Devolução de estoque precisa de conferência · PS-{id_stokki}", html, email_cfg)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"e-mail da devolução PS-{id_stokki} falhou: {e}")
    try:
        import notificar_whatsapp
        notificar_whatsapp.avisar_devolucao_pendente(id_stokki, embarcador, motivo, config)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"WhatsApp da devolução PS-{id_stokki} falhou: {e}")


def processar_devolucoes_do_ciclo(conn, config: dict, simular: bool = False) -> dict:
    """Devolve ao estoque o saldo preso no Virtual dos pedidos cancelados (fila stokki_devolucoes).
    Desligada (stokki.devolucao_cancelamento.ativo) ou sem pendente: não abre sessão nenhuma. A conta admin
    entra sob a trava do worker só durante a leitura; a provider é pega por pedido, com espera curta."""
    from contextlib import contextmanager
    from stokki import devolucao_estoque as dev
    from stokki import devolucao_executor as exe
    from stokki import mover_virtual
    zeros = {"feitas": 0, "parciais": 0, "nada": 0, "falhas": 0, "esperando": 0}
    if not dev.ligado(config):
        return zeros
    fila = dev.pendentes(conn)
    if not fila:
        return zeros
    if simular:
        logger.info(f"SIMULAÇÃO: {len(fila)} devolução(ões) ficam como estão.")
        return zeros

    @contextmanager
    def abrir_admin():
        conta = sessao_uso.adquirir(DONO_TRAVA, ttl_segundos=10 * 60, esperar_segundos=exe.ESPERA_CONTA_SEGUNDOS,
                                    alternativa=True)
        if not conta:
            raise exe.ContaOcupada(f"Stokki ocupada por '{sessao_uso.em_uso()}'")
        try:
            yield StokkiSession(config, conta=conta if isinstance(conta, str) else None)
        finally:
            sessao_uso.liberar(DONO_TRAVA)

    def avisar_galpao(id_stokki, cliente_id, itens):
        _criar_demanda_devolucao(id_stokki, _nome_embarcador_stokki(conn, cliente_id), itens)
        return _avisar_devolucao_galpao(conn, config, id_stokki, cliente_id, itens)

    def avisar_operacao(id_stokki, cliente_id, motivo):
        _avisar_devolucao_operacao(config, id_stokki, _nome_embarcador_stokki(conn, cliente_id), motivo)

    return exe.processar_pendentes(conn, config, simular=simular, abrir_admin=abrir_admin, mover=mover_virtual.mover,
                                   avisar_galpao=avisar_galpao, avisar_operacao=avisar_operacao)


# ── DANFE do XML original ──────────────────────────────────────────────────────

_DANFE_SEM_GERAR: set[str] = set()   # chaves em que a geracao falhou neste processo: nao insiste a cada 20 s


def gerar_danfes_dos_envios(conn, horas: int = 48, por_ciclo: int = 10) -> int:
    """PDF da NF original assim que o cliente lanca o XML (Hugo, 02/12/2026): os documentos do pedido
    na /pedidos do painel ja o encontram pronto. Sempre do XML que o cliente mandou (xml_path), nunca do
    convertido que vai pra Stokki. So envios recentes; os antigos nascem na primeira abertura da tela.
    No maximo `por_ciclo` por passada (~0,5 s cada), pra um lote grande nao segurar a fila de envios."""
    corte = (datetime.now() - timedelta(hours=horas)).strftime("%Y-%m-%d %H:%M:%S")
    feitas = 0
    for r in conn.execute(
            "SELECT xml_path, chave_nfe FROM portal_envios WHERE criado_em >= ? AND lower(xml_path) LIKE '%.xml' "
            "AND coalesce(chave_nfe, '') != '' AND chave_nfe NOT LIKE '99%' "
            "AND coalesce(status, '') NOT IN ('CANCELADO', 'DUPLICADO') ORDER BY id DESC", (corte,)).fetchall():
        chave = r["chave_nfe"]
        if chave in _DANFE_SEM_GERAR or (danfe_original.PASTA / f"{chave}.pdf").is_file():
            continue
        if danfe_original.gerar(ep.caminho_xml(dict(r))):
            feitas += 1
        else:
            _DANFE_SEM_GERAR.add(chave)
        if feitas >= por_ciclo:
            break
    if feitas:
        logger.info(f"DANFE do XML original gerada pra {feitas} envio(s).")
    return feitas


# ── Ciclo ──────────────────────────────────────────────────────────────────────

def ciclo(config: dict, simular: bool = False, headless: bool = True) -> dict:
    ep.limpar_temporarios()
    conn = ep.conectar()
    try:
        lote_max = int(_cfg_portal(config).get("lote_maximo") or 30)
        resetar_orfaos(conn, avisar=lambda e, m, err, acao="cancelamento": _avisar_operacao(conn, config, e, m, err, acao=acao))
        total = {"lotes": 0, "criados": 0, "duplicados": 0, "erros": 0, "adiados": 0}
        try:   # antes da fila: o PDF existe em ate um ciclo depois do envio, com a Stokki ocupada ou nao
            total["danfes"] = gerar_danfes_dos_envios(conn)
        except Exception as e:  # noqa: BLE001 -- PDF a mais nunca derruba a fila de envios
            logger.warning(f"DANFE do XML original falhou: {e}")
        try:
            total["cancelamentos"] = processar_cancelamentos_do_ciclo(conn, config, simular=simular)
        except Exception as e:  # noqa: BLE001 -- cancelamento não derruba a fila de envios
            logger.error(f"cancelamentos falharam: {e}\n{traceback.format_exc()}")
        try:
            total["cancelamentos_painel"] = processar_cancelamentos_painel_do_ciclo(conn, config, simular=simular)
        except Exception as e:  # noqa: BLE001 -- a fila do painel não derruba a fila de envios
            logger.error(f"cancelamentos do painel falharam: {e}\n{traceback.format_exc()}")
        try:
            total["reenvios_painel"] = processar_reenvios_painel_do_ciclo(conn, config, simular=simular)
        except Exception as e:  # noqa: BLE001 -- a fila do painel não derruba a fila de envios
            logger.error(f"reenvios do painel falharam: {e}\n{traceback.format_exc()}")
        try:
            total["retomadas"] = processar_retomadas_do_ciclo(conn, config, simular=simular)
        except Exception as e:  # noqa: BLE001 -- retomada não derruba a fila de envios
            logger.error(f"retomadas falharam: {e}\n{traceback.format_exc()}")
        try:
            total["devolucoes"] = processar_devolucoes_do_ciclo(conn, config, simular=simular)
        except Exception as e:  # noqa: BLE001 -- devolução de estoque não derruba a fila de envios
            logger.error(f"devoluções falharam: {e}\n{traceback.format_exc()}")
        rows = conn.execute("SELECT * FROM portal_envios WHERE status = 'NA_FILA' ORDER BY cnpj_embarcador, criado_em, id").fetchall()
        por_cliente: dict[str, list[dict]] = {}
        for r in rows:
            por_cliente.setdefault(r["cnpj_embarcador"], []).append(dict(r))
        for cnpj, envios in por_cliente.items():
            for i in range(0, len(envios), lote_max):
                resumo = processar_lote(conn, cnpj, envios[i:i + lote_max], config, simular=simular, headless=headless)
                total["lotes"] += 1
                for k in ("criados", "duplicados", "erros", "adiados"):
                    total[k] += resumo.get(k, 0)
        # Fluxo Cross (25/10): troca da NF dos pedidos criados com o item XD.
        # Depois dos lotes, pra o pedido criado neste ciclo já entrar.
        try:
            total["trocas_nf"] = tq.processar_pendentes(conn, config, simular=simular)
        except Exception as e:  # noqa: BLE001 -- troca de NF não derruba a fila de envios
            logger.error(f"trocas de NF falharam: {e}\n{traceback.format_exc()}")
        try:
            total["conciliados"] = reconciliar_codigos(conn, None if simular else config)
        except Exception as e:
            logger.warning(f"conciliação de códigos falhou: {e}")
        return total
    finally:
        conn.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Worker da fila de envio de pedidos do portal do cliente")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--loop", action="store_true", help="roda pra sempre, um ciclo a cada 20 s (serviço)")
    g.add_argument("--uma-vez", action="store_true", help="um ciclo só")
    p.add_argument("--simular", action="store_true", help="não toca a Stokki: marca como criado (teste local)")
    p.add_argument("--visivel", action="store_true", help="abre o navegador na tela (debug)")
    args = p.parse_args(argv)
    if not args.loop and not args.uma_vez:
        args.uma_vez = True
    config = carregar_config()
    if args.loop:
        logger.info(f"worker iniciado (ciclo a cada {INTERVALO_LOOP_SEGUNDOS}s{' · SIMULAÇÃO' if args.simular else ''})")
        while True:
            try:
                r = ciclo(config, simular=args.simular, headless=not args.visivel)
                if r["lotes"] or any((r.get("cancelamentos") or {}).values()) or any((r.get("retomadas") or {}).values()) or any((r.get("devolucoes") or {}).values())                         or any(v for k, v in (r.get("trocas_nf") or {}).items() if k != "adiados"):
                    logger.info(f"ciclo: {r}")
            except Exception as e:
                logger.error(f"ciclo falhou: {e}\n{traceback.format_exc()}")
            time.sleep(INTERVALO_LOOP_SEGUNDOS)
    r = ciclo(config, simular=args.simular, headless=not args.visivel)
    logger.info(f"ciclo: {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
