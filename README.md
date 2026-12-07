# Steam Idler

App para Windows que soma horas de jogo na Steam em segundo plano, **sem instalar nem abrir o jogo**.
Interface em vermelho e preto, com bandeja do sistema, temas e uma aba de configurações.

Criado por **jot4z**.

## Como funciona

Para cada jogo ligado, o app abre um processo minúsculo que se anuncia para a Steam com o AppID daquele jogo
(usando a `steam_api64.dll`). A Steam entende que o jogo está aberto e passa a contar o tempo.
Nada do jogo é baixado ou executado.

## Recursos

- Liga e desliga vários jogos ao mesmo tempo, cada um com status e tempo rodando
- Funciona com jogos **não instalados** (basta estarem na sua conta)
- Importa a biblioteca inteira (chave gratuita da API da Steam, opcional) ou adiciona por AppID
- Fica na bandeja do Windows e pode abrir junto com o PC
- Retoma os jogos sozinho e tenta de novo se a Steam ainda não abriu
- Temas prontos e cor de destaque personalizável

## Baixar

Pegue o `SteamIdler-windows.zip` na página de [Releases](../../releases), extraia a pasta e abra o `SteamIdler.exe`.
A Steam precisa estar aberta e logada.

> O Windows pode mostrar um aviso do SmartScreen ou do antivírus, porque o executável não é assinado.
> O código está todo neste repositório, e você pode compilar você mesmo.

## Rodar pelo código

Requer Python 3.8+ (64 bits).

```bat
pip install -r requirements.txt
python steam_idler.py
```

Ou dê dois cliques no `run.bat`.

## Compilar o .exe

```bat
build.bat
```

O resultado fica em `dist\SteamIdler\SteamIdler.exe`. No GitHub, o workflow **Build EXE** faz isso sozinho
sempre que você cria uma tag de versão (`v1.0.0`, por exemplo) e anexa o `.zip` na release.

## Dados e privacidade

As configurações ficam em `%APPDATA%\SteamIdler\config.json`, só no seu PC. Se você importar a biblioteca,
a chave da API é salva ali e usada apenas para pedir a lista dos seus jogos à Steam. Nunca envie esse arquivo
para ninguém nem para o repositório.

## Aviso

Projeto independente, sem ligação com a Valve ou com a Steam. Simular um jogo aberto pode ir contra os termos
de uso da Steam; use por sua conta e risco. Não use em jogos com anti-cheat nem para pedir reembolso depois de
acumular horas.

## Licença

[MIT](LICENSE) © jot4z
