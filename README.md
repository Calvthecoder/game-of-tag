# Red Light Tag · 線上紅綠燈

[English](#english) · [繁體中文](#繁體中文)

## English

Red Light Tag is a real-time multiplayer tag game for desktop and mobile browsers. The Python server uses only the standard library.

### Run the game

Run the server from the project folder.

```bash
python3 server/server.py
```

Use PowerShell on Windows.

```powershell
py .\server\server.py
```

Open http://localhost:8000 on the computer running the server. For phones or other computers on the same Wi-Fi network, use the LAN address printed by the server (for example, http://192.168.1.23:8000).

1. Create a room and share the six-digit room code.
2. Guests enter the room code and join.
3. With at least four players, the host can start the round.

Use the exit button in the lobby, during a round, or on the results screen to return to the home screen. The previous room code remains in the input field for rejoining once the room is back in the lobby.

### Controls

| Action | Computer | Phone |
| --- | --- | --- |
| Move | WASD or arrow keys | Joystick |
| Enter red light (children only) | Q | Stop button |
| Fire a freeze bullet | E | Snowflake button |
| Place a slow trap (both teams) | R | Trap button |

Place a slow trap on open ground. It appears as a circle with a cross at your feet. Children place orange traps and witches place purple traps. A trap arms after 0.5 seconds and slows an opponent who triggers it by 25% for 1.5 seconds. Each team shares a 12-second cooldown.

### Game settings

The host chooses three settings in the lobby. Guests see the same controls locked, and every change reaches the whole room immediately. Defaults are the middle option.

| Setting | Options | Effect |
| --- | --- | --- |
| Difficulty (bots) | Easy / **Normal** / Hard | Easy bots react slowly, run late, rarely shoot and walk slower. Hard bots re-plan faster, flee earlier, use red light and freeze bullets more, value items and catches more, and place slow traps. Normal is the original behaviour. |
| Map complexity | Simple / **Standard** / Complex | Simple removes the 1x1 blocks (24 walls). Standard is the original 36 walls. Complex adds four more walls (40). Spawn corners, item spawns and routes stay clear on every map. |
| Item spawn speed | Slow / **Standard** / Fast | Speed and ammo items spawn at 0.7x, 1.0x or 1.4x frequency. It stacks with the player-count rate and the last-minute 30% boost. |

Settings are stored per room, survive rounds, and are fixed once a round starts. Protocol: `C_SETTINGS 0x0A` (host, lobby only), `S_SETTINGS 0x90`, and `S_START` carries them as f32 values 16-18 (map, difficulty, items).

### Bots

The host can add or remove bots in the lobby. Add three bots to play solo. Bots leave once every human player has left.

Bots use A* routes based on wall geometry and their current body size, including size changes during speed boosts. They can chase or rescue around walls and choose open escape directions when threatened. Both teams weigh walking distance against the value of an item, such as replenishing freeze ammo or clearing slowdown with a speed boost.

```bash
python3 server/bots.py 3 --room 123456  # Add three bots to this room, then start the round as host
python3 server/bots.py 9              # Run a nine-bot test and print bandwidth and latency
python3 server/server.py --seconds 30 # Use shorter rounds for testing
```

Open http://localhost:8000/?touch on a computer to see the phone controls.

### Computer Networks course demonstration

This branch builds on commit `a7026705`. The presentation topic is **Session Recovery in a Real-Time WebSocket Multiplayer Game**.

1. Start the game and open http://localhost:8000/?demo=1. Four human players make it easier to assign two children, A and B, for the demonstration. For solo testing, add three bots.
2. Open the **Network** panel to view connection status and application-layer RTT. In the browser developer tools, use **Network → WS** to inspect the HTTP `101` handshake and WebSocket messages.
3. Have child A enter red light, then use **Simulate a 5-second disconnect** in the panel. A's WebSocket closes. B can see A's offline status, touch A to release them from red light, or press R to place a slow trap during the disconnect.
4. A's tab opens a new WebSocket and sends `C_RESUME`. The server restores A's seat and sends the current game state. After `S_RESUMED`, the demo panel shows the result, the time from starting the new connection to completing recovery, and the number of payload bytes received.
5. Restart with `py .\server\server.py --resume-seconds 3` and repeat the five-second disconnect. The server reports that the seat has expired. To change the default retention in code during the demo, edit `RESUME_SECONDS` in `server/server.py`.

| Action | Application messages | What to observe |
| --- | --- | --- |
| Create or join a room | Client sends `C_ENABLE_RESUME` and then receives a private `S_SESSION` upon joining | Each seat has its own recovery token |
| Disconnect during a round | The socket closes or the server stops hearing from the client. Peers receive `S_PRESENCE` | The round continues and the seat is reserved for 15 seconds by default. Red-light, green-light, and capture rules continue to apply |
| Reconnect | The new socket sends `C_RESUME`, receives the current game state and then receives `S_RESUMED` | The room code and player ID are preserved. Player state, projectiles, items, traps, cooldowns and the countdown reflect the current round |
| Leave voluntarily | `C_LEAVE → S_LEFT` | The seat is released immediately. If the host leaves, the role passes to another player. The same WebSocket can join a room again |

Record the room code, player ID, recovery time, payload size and game state before and after disconnecting. The browser sends `C_PING` every two seconds and uses the matching `S_PONG` sequence number to calculate RTT. The server closes a recovery-enabled client's connection after eight seconds without a message. Recovery time runs from starting the new WebSocket connection through receiving `S_RESUMED`. The reported byte count measures game-message payloads received during that interval.

If the round ends while the seat is reserved, the player returns to the same room's lobby. The recovery token stays in the current tab, so use that tab's disconnect button for the demonstration.

### Branch contributions

**Meng-Xuan Wu (Mark)**

- Implemented **same-match WebSocket recovery**. The server reserves the player's seat for 15 seconds by default, restores the same player ID, and synchronizes characters, items, projectiles, traps and the countdown.
- Added **voluntary room exit and host handover**. `C_LEAVE` and `S_LEFT` release the seat and let the player create or join another room over the same WebSocket.
- Improved **bot navigation and item selection** with A* routing and clearance for different body sizes. Fixed an error that stopped child bots when items spawned and weighted item choices by travel distance, ammo and slowdown.
- Added the **computer networks demo and end-to-end tests**. The panel displays application-layer RTT and measures recovery time and payload size in demo mode. Tests cover seat recovery, expiration, room exit, and bots navigating around walls to collect items.

- **Pei-Chun Wu (Eva)**

- Designed the **room settings protocol and server broadcast**. Implemented `C_SETTINGS` and `S_SETTINGS` along with server-side validation, broadcasting state updates over TCP to keep every client synchronized.
- Built the **lobby settings interface**. Only the room host can edit the configuration, while guests see the synchronized, read-only state in real time.
- Implemented **effective in-game settings**. Added three bot difficulty levels (running as socket clients speaking the same protocol), three map variants identical on client and server, and a scalable item spawn rate.
- Wrote **end-to-end tests** that exercise settings synchronization, host permissions, and gameplay behaviors through real sockets.

### Tests

```bash
python3 tests/test_game.py
```

This command runs game-rule tests and end-to-end tests against a live server.

### Project files

| Path | Purpose |
| --- | --- |
| `server/server.py` | HTTP and WebSocket over asyncio sockets, game rooms and the 60 Hz game loop |
| `server/game.py` | Game rules, spreadsheet-based balance values and collision handling |
| `server/protocol.py` | Binary game messages and WebSocket framing |
| `server/bots.py` | Bot players and load testing |
| `server/navigation.py` | Shared arena grid and collision-aware A* routes |
| `tests/test_game.py` | Game-rule and end-to-end tests with real WebSocket clients |
| `client/` | Browser interface, canvas rendering, input and movement prediction |
| `DEVLOG.md` | Project development log |

## 繁體中文

《線上紅綠燈》是可在電腦和手機瀏覽器遊玩的即時多人追逐遊戲。Python 伺服器只使用標準函式庫。

### 啟動遊戲

在專案資料夾執行下列指令。

```bash
python3 server/server.py
```

Windows 可以用 PowerShell 執行。

```powershell
py .\server\server.py
```

開伺服器的電腦可用 http://localhost:8000。其他連上同一個 Wi-Fi 的電腦或手機，可以使用伺服器印出的區網網址，例如 http://192.168.1.23:8000。

1. 一位玩家點 **建立新房間**，分享六位數房號。
2. 其他玩家輸入房號，再點 **加入房間**。
3. 湊滿四位玩家後，房主點 **全員就位，出發！** 開局。

大廳、對局和結果畫面都有退房按鈕。回到首頁後，輸入欄會保留原房號，等房間回到大廳即可再次加入。

### 操作

| 動作 | 電腦 | 手機 |
| --- | --- | --- |
| 移動 | WASD 或方向鍵 | 搖桿 |
| 亮紅燈（小朋友） | Q | 停 |
| 發射冰凍子彈 | E | 雪花按鈕 |
| 放減速陷阱（兩隊皆可） | R | 陷阱 |

在空地按 **R** 或點 **陷阱**，會在腳下放一個有叉號的圓圈。小朋友的陷阱是橘色，巫婆的是紫色。陷阱在 0.5 秒後啟動，對方觸發時會減速 25%，持續 1.5 秒。同一隊共用 12 秒冷卻。

### 遊戲設定

房主可在大廳調整三項設定，其他玩家看到同樣的選項但無法修改，變更會即時同步給全房間。預設都是中間選項。

| 設定 | 選項 | 效果 |
| --- | --- | --- |
| 難度（機器人） | 簡單 / **普通** / 困難 | 簡單：反應慢、較晚逃跑、很少射擊、走得較慢。困難：重新規劃路線更快、更早逃跑、更常用紅燈與冰凍子彈、更重視道具與抓人，並會放減速陷阱。普通維持原本行為。 |
| 地圖複雜度 | 簡單 / **標準** / 複雜 | 簡單拿掉 1x1 小方塊（24 面牆）；標準為原本的 36 面牆；複雜多 4 面牆（40 面）。三種地圖的出生角落、道具點與路線都保證可通行。 |
| 道具生成速度 | 慢 / **標準** / 快 | 速度與子彈道具的生成頻率為 0.7 倍 / 1.0 倍 / 1.4 倍，並與人數倍率、最後 60 秒加速相乘。 |

設定跟著房間保存，跨局保留，開局後鎖定。協定：`C_SETTINGS 0x0A`（僅房主、僅大廳）、`S_SETTINGS 0x90`，`S_START` 以 f32 索引 16–18 帶入該局設定（地圖、難度、道具）。

### 機器人

房主可在大廳加入或移除機器人。加入三隻即可單人遊玩。真人玩家全數離開後，機器人會自行離開。

機器人依照地圖牆面和角色當前體型進行 A* 尋路，加速後變大時也會計算通行空間。它們可以繞牆追人、救人，遇到威脅時會往可通行的方向撤退。兩隊都會用實際路程和道具用途來挑選道具，例如補充冰凍子彈或用加速解除減速。

```bash
python3 server/bots.py 3 --room 123456  # 加入三隻機器人，再由房主開局
python3 server/bots.py 9              # 用九隻機器人自動對戰並列出頻寬及延遲
python3 server/server.py --seconds 30 # 使用較短的回合進行測試
```

在電腦開啟 http://localhost:8000/?touch，即可查看手機觸控操作。

### 計算機網路期末展示

本分支以 `a7026705` 為基準。展示主題是 **Session Recovery in a Real-Time WebSocket Multiplayer Game**。

1. 正常啟動後，開啟 http://localhost:8000/?demo=1。四位真人開局較方便安排 A、B 都是小朋友。自己測試時可加入三隻機器人。
2. 開 **網路** 面板查看連線狀態和應用層 RTT。在瀏覽器開發者工具的 **Network → WS** 查看 HTTP `101` 握手與 WebSocket 訊息。
3. 讓小朋友 A 亮紅燈，再按 **模擬斷線 5 秒**。A 的 WebSocket 會關閉。B 可看到 A 暫時離線，走近解除紅燈，或在 A 斷線期間按 R 放減速陷阱。
4. A 的同一分頁會建立新 WebSocket 並送出 `C_RESUME`。伺服器恢復原玩家席位並傳送當前遊戲狀態。收到 `S_RESUMED` 後，展示面板會顯示恢復結果、從開始新連線到同步完成的耗時，以及收到的遊戲 payload 位元組數。
5. 用 `py .\server\server.py --resume-seconds 3` 重新啟動，重做五秒斷線。伺服器會回報席位已到期。口試需要更改原始碼時，可修改 `server/server.py` 裡的 `RESUME_SECONDS`。

| 操作 | 應用層訊息 | 驗證方式 |
| --- | --- | --- |
| 建房或加入 | 用戶端送出 `C_ENABLE_RESUME`，加入後收到私有的 `S_SESSION` | 每個玩家席位都有自己的重連憑證 |
| 對局中斷線 | 連線關閉或伺服器收不到訊息，其他玩家收到 `S_PRESENCE` | 原局繼續模擬，預設保留席位 15 秒。紅綠燈和被抓條件照常運作 |
| 重連 | 新連線送出 `C_RESUME`，收到當前遊戲狀態，再收到 `S_RESUMED` | 確認房號與玩家 ID 相同，角色、子彈、道具、陷阱、冷卻和倒數反映原局當下狀態 |
| 主動退房 | `C_LEAVE → S_LEFT` | 席位立即釋放。若房主離開，由其他玩家接任。原 WebSocket 可再加入房間 |

測試時記錄房號、玩家 ID、恢復耗時、payload 大小和斷線前後的遊戲狀態。瀏覽器每兩秒送一次 `C_PING`，用同序號的 `S_PONG` 算 RTT。伺服器連續八秒收不到支援重連的用戶端訊息時會關閉連線。恢復耗時從開始建立新 WebSocket 算到收到 `S_RESUMED`。同步量是這段時間收到的遊戲訊息 payload 大小。

若回合在席位保留期間結束，重連會回到同一房間的大廳。重連憑證保存在進行中的分頁，展示時請用該分頁的斷線按鈕。

### 本次分支貢獻

**吳孟軒（Mark）**

- 實作 **WebSocket 同局重連**，斷線後預設保留玩家席位 15 秒。玩家用原 ID 回到同一局時，伺服器會補同步角色、道具、子彈、陷阱和倒數。
- 加入 **主動退房與房主交接**，透過 `C_LEAVE` 和 `S_LEFT` 釋放席位，讓玩家用原本的 WebSocket 回首頁後再建房或加入。
- 改進 **Bot 的 A* 尋路與道具選擇**，依地圖牆面與角色大小繞路，修正小朋友 Bot 在道具出現後停止移動的錯誤，並依行走距離、彈藥和減速狀態評估道具。
- 加入 **計算機網路展示與端對端測試**，在面板呈現應用層 RTT，並在展示模式下量測重連耗時與補同步資料量。測試涵蓋席位恢復、逾期、退房及 Bot 繞牆撿道具。

- **吳沛純 (Eva)**

- 設計**房間設定協定與伺服器廣播機制**。實作 `C_SETTINGS` 與 `S_SETTINGS` 協定及伺服器端驗證，並透過 TCP 廣播狀態更新，確保所有用戶端保持同步。
- 建立**大廳設定介面**。僅限房主能夠編輯房間設定，訪客則可即時檢視同步的唯讀狀態。
- 實作**遊戲內有效設定機制**。包含三級 AI 機器人難度（機器人為使用同一套協定的 socket 用戶端）、前後端完全一致的三種地圖變體，以及可動態調整的道具生成頻率。
- 撰寫**端對端測試（End-to-End Tests）**，透過真實 socket 連線驗證設定同步、房主權限控管以及遊戲內的實際運作行為。

### 測試

```bash
python3 tests/test_game.py
```

### UIUX
**李孟潔**

- **像素風格介面**：重新設計首頁、房間大廳與結算畫面，統一配色、字體和復古按鈕。
- **角色與場景設計**：小朋友與巫婆像素角色，搭配草原場地及具有枝葉層次的像素草叢障礙物。
- **手機響應式操作**：直式採下方搖桿與技能按鈕，橫式預留左右操作區，支援安全邊距與畫面旋轉。
- **電腦滿版排版**：依視窗大小調整內容與間距，避免整頁捲動。
- **即時玩家資訊**：電腦版兩側顯示各陣營玩家的存活、出局、冰凍、加速與紅燈保護狀態。
- **加速視覺回饋**：以隨移動方向轉向的黃色噴射光尾，取代原本的加速方框。
- **中文操作提示**：補充房間加入、等待玩家、角色任務與勝負提示，降低初次遊玩的理解門檻。



這個指令會執行遊戲規則測試，並啟動實際伺服器進行端對端測試。

### 專案檔案

| 路徑 | 用途 |
| --- | --- |
| `server/server.py` | 以 asyncio socket 實作 HTTP 與 WebSocket，管理房間和 60 Hz 遊戲迴圈 |
| `server/game.py` | 遊戲規則、試算表平衡數值與碰撞判定 |
| `server/protocol.py` | 二進位遊戲訊息和 WebSocket framing |
| `server/bots.py` | 機器人玩家與負載測試 |
| `server/navigation.py` | 共用地圖格線與考量碰撞的 A* 路線 |
| `tests/test_game.py` | 規則測試及使用實際 WebSocket 用戶端的端對端測試 |
| `client/` | 瀏覽器介面、Canvas 繪圖、輸入與移動預測 |
| `DEVLOG.md` | 專案開發歷程 |
