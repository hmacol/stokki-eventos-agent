# Fix wave final - cadastro-produto

- I1: wms.upsert_produto_stokki adota por (embarcador_id, SKU) qualquer linha com cadastro_estado NOT NULL e stokki_id NULL, move pra NA_STOKKI com evento sync-stokki (de = estado real). Job: UNIQUE de stokki_id vira "conflito" (resumo, sem exit 1) e evento de falha identico ao ultimo nao se repete.
- I2: produto_usa_caixas so usa a regra por embarcador; coluna continua gravada (Fase 2).
- I3: _criar_pendentes nao cria pendente se EAN/DUN do item ja e de produto conhecido.
- Minors: rollback em entradas, _gravar_campos com guarda de estado + rowcount, MAPA ajustado.
- Testes novos falham no HEAD anterior (verificado em copia de git archive) e passam agora.
