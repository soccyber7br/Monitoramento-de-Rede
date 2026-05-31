# Prova de Conceito — Network Monitor v2.2

---

## 1. Objetivo

Este documento descreve a Prova de Conceito (POC) da ferramenta **Network Monitor v2.2**, aplicação desktop desenvolvida para monitoramento contínuo de disponibilidade e qualidade de conectividade de hosts críticos via ICMP (ping) e HTTP/HTTPS. A ferramenta foi concebida para uso direto pela equipe de NOC/TI, sem dependência de infraestrutura externa (agentless, sem banco de dados, sem servidor).

---

## 2. Escopo

A POC contempla os seguintes cenários de validação:

- Monitoramento simultâneo de múltiplos hosts (ICMP e HTTP)
- Detecção e ciclo de vida completo de incidentes (abertura, leituras, fechamento)
- Exportação de relatórios em CSV e HTML
- Operação em ambiente Windows sem instalação de dependências externas (distribuição via `.exe`)

---

## 3. Arquitetura da Solução

```
┌─────────────────────────────────────────────────────┐
│                 Network Monitor v2.2                │
│                                                     │
│  ┌─────────────┐   ┌──────────────────────────┐    │
│  │ Config Panel│   │     Results Panel         │    │
│  │  - Hosts    │   │  - Treeview (live stats)  │    │
│  │  - Thresholds│  │  - Legenda de estados     │    │
│  │  - Auto-save│   │  - Log de eventos         │    │
│  └─────────────┘   └──────────────────────────┘    │
│                                                     │
│  ┌──────────────────────────────────────────────┐   │
│  │           Engine de Monitoramento            │   │
│  │  Thread por host → Result Queue → UI Tick    │   │
│  └──────────────────────────────────────────────┘   │
│                                                     │
│  ┌──────────────┐   ┌──────────────────────────┐   │
│  │  ICMP Worker │   │      HTTP Worker          │   │
│  │  subprocess  │   │  urllib (HEAD request)    │   │
│  │  ping -n 1   │   │  SSL sem verificação      │   │
│  └──────────────┘   └──────────────────────────┘   │
└─────────────────────────────────────────────────────┘
```

**Stack:** Python 3.8+ · Tkinter · stdlib only (subprocess, threading, urllib, csv, ssl)  
**Distribuição:** PyInstaller `--onefile --windowed` → `.exe` portátil (~12 MB)  
**SO suportado:** Windows 10/11 (64-bit)

---

## 4. Funcionalidades Validadas

### 4.1 Métodos de Teste

| Método | Protocolo | Implementação | Informações coletadas |
|--------|-----------|---------------|-----------------------|
| PING | ICMP | `ping -n 1 -w <timeout>` via subprocess | Latência (ms), timeout, sem resposta |
| HTTP | HTTP/HTTPS | `urllib HEAD` com SSL sem verificação | Latência (ms), HTTP status code |

### 4.2 Estados de Incidente

| Estado | Símbolo | Critério padrão |
|--------|---------|-----------------|
| **ONLINE** | `●` verde | Respondendo dentro dos thresholds |
| **INSTÁVEL** | `~` amarelo | Latência ≥ 150 ms **ou** perda ≥ 5% (últimos 10 ciclos) |
| **DEGRADADO** | `▲` laranja | Latência ≥ 300 ms **ou** perda ≥ 20% (últimos 10 ciclos) |
| **INDISPONÍVEL** | `✕` vermelho | Sem resposta — timeout ou falha total |
| **AGUARDANDO** | `○` cinza | Primeiro ciclo ainda não concluído |

> Todos os thresholds são configuráveis em tempo real via painel lateral.  
> A recuperação exige N ciclos consecutivos OK (padrão: 3) antes de fechar o incidente — evita falsos positivos por oscilação momentânea.

### 4.3 Ciclo de Vida do Incidente

```
[ONLINE] ──► [INSTÁVEL/DEGRADADO/INDISPONÍVEL]  → Abertura do incidente
                        │
                        ▼
              [Leituras acumuladas]  → Timestamp, estado, latência, perda%, erro
                        │
                        ▼ (N ciclos OK consecutivos)
              [RESTABELECIDO]  → Fechamento com duração total registrada
```

Incidentes em aberto são exportáveis a qualquer momento, sem necessidade de aguardar fechamento.

### 4.4 Exportação

| Tipo | Formato | Conteúdo |
|------|---------|----------|
| Relatório geral | CSV / HTML | Estatísticas de todos os hosts + incidentes + log de eventos |
| Incidentes (todos) | CSV | Abertura, leituras e fechamento de todos os incidentes da sessão |
| Incidentes em aberto | CSV | Apenas incidentes ativos no momento da exportação |
| Incidente individual | CSV | Exportação granular por incidente a partir da janela de detalhe |
| Auto-save | CSV / HTML / Ambos | Agendado a cada 30 min para pasta configurável |

### 4.5 Interface

- **Treeview ao vivo:** atualização a cada 1 segundo com sparkline de latência, uptime, jitter, min/avg/max
- **Legenda de estados:** barra fixa acima da tabela com tooltip explicativo por estado
- **Log de eventos:** filtrável por tipo (Todos / Falhas / Incidentes / OK / Info)
- **Janela de incidentes:** histórico completo por host com abas por incidente e exportação individual
- **Header animado:** indicador de pulso (ativo/parado) + contadores globais em tempo real

---

## 5. Hosts Monitorados na POC

| Grupo | Nome | Alvo | Método |
|-------|------|------|--------|
| DNS | Google DNS | 8.8.4.4 | PING |
| DNS | Cloudflare DNS | 1.1.1.1 | PING |
| Cloud | AWS | aws.amazon.com | PING |
| Cloud | Google Cloud | cloud.google.com | PING |
| Cloud | Azure | azure.microsoft.com | PING |
| HTTP | Amazon | https://www.amazon.com.br | HTTP |
| HTTP | Google | https://www.google.com | HTTP |
| HTTP | Microsoft | https://www.microsoft.com | HTTP |

---

## 6. Configuração Padrão

| Parâmetro | Valor padrão |
|-----------|-------------|
| Intervalo entre testes | 3 segundos |
| Timeout por teste | 3 segundos |
| Latência → INSTÁVEL | 150 ms |
| Latência → DEGRADADO | 300 ms |
| Perda → INSTÁVEL | 5% |
| Perda → DEGRADADO | 20% |
| Ciclos p/ recuperação | 3 |
| Auto-save intervalo | 30 minutos |
| Auto-save formato padrão | HTML |

---

## 7. Requisitos

### 7.1 Execução via `.exe` (usuário final)
- Windows 10/11 64-bit
- Sem instalação de Python ou dependências
- Permissão para executar ICMP (ping) — normalmente disponível para usuários padrão

### 7.2 Execução via script Python (ambiente de desenvolvimento)
- Python 3.8+
- Bibliotecas: apenas stdlib (`tkinter`, `subprocess`, `threading`, `urllib`, `csv`, `ssl`, `re`, `os`, `queue`)
- Nenhum `pip install` necessário

### 7.3 Build do executável
```bash
pip install pyinstaller
pyinstaller --onefile --windowed --icon="icone.ico" --name "NetworkMonitor" network_monitor_V2.py
# Saída: dist\NetworkMonitor.exe
```

---

## 8. Limitações Conhecidas

| Limitação | Impacto | Observação |
|-----------|---------|------------|
| Sem persistência entre sessões | Incidentes e estatísticas são perdidos ao fechar | Mitigado pelo auto-save em CSV/HTML |
| ICMP pode ser bloqueado por firewall | Host aparece como INDISPONÍVEL mesmo respondendo HTTP | Usar método HTTP para esses hosts |
| HTTP usa HEAD request | Alguns servidores rejeitam HEAD (retornam 405) | Tratado como sucesso se houver resposta |
| Monitoramento local apenas | Não há agente remoto nem coleta distribuída | Escopo da POC é visão do ponto do operador |
| Windows only | Linux/macOS não suportados na distribuição `.exe` | Script Python roda em qualquer SO com ajuste no comando ping |

---

## 9. Critérios de Aceitação da POC

| # | Critério | Validação |
|---|----------|-----------|
| 1 | Detecção de indisponibilidade em até 2 ciclos | Timeout → estado INDISPONÍVEL imediato |
| 2 | Abertura de incidente automática | Log registra evento com timestamp e estado |
| 3 | Fechamento de incidente após recuperação | 3 ciclos OK consecutivos → RESTABELECIDO |
| 4 | Exportação de incidente em aberto | Botão "⚡ Exportar Em Aberto CSV" disponível a qualquer momento |
| 5 | Relatório HTML legível sem dependências | Arquivo HTML standalone, sem servidor web |
| 6 | Execução sem instalação | `.exe` portátil funciona em máquina limpa Windows |

---

## 10. Conclusão

A POC demonstra viabilidade completa da ferramenta para uso em ambientes NOC/TI como solução leve de monitoramento de primeiro nível. A ausência de dependências externas, a distribuição como executável único e a exportação granular de incidentes tornam a ferramenta adequada para operação em ambientes com restrições de instalação de software ou acesso à internet.

---

*Network Monitor v2.2 — Renata Scheiner e Erico Mattos| Documento gerado para fins de avaliação técnica.*
