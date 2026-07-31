"""Robux Monitor 24h.

Aplicação desktop para monitorar os Robux ganhos nas últimas 24 horas
(janela rolante, não "hoje") a partir do Creator Dashboard do Roblox.

Módulos:
    models      -- Estruturas de dados tipadas (Sale, SaleStats, ...).
    utils       -- Datas/timezone, formatação, rate limiting, logging.
    settings    -- Configuração persistente e gerenciamento de cookies.
    database    -- Persistência SQLite (tabelas sales, history, settings).
    scraper     -- Coleta via API interna do Roblox (+ fallback Playwright).
    charts      -- Gráficos matplotlib embutidos na UI.
    ui          -- Interface CustomTkinter.
    main        -- Ponto de entrada (GUI e CLI).
"""

from __future__ import annotations

__all__ = ["__version__", "APP_NAME"]

__version__ = "1.0.0"
APP_NAME = "Robux Monitor 24h"
