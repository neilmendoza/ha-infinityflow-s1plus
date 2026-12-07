# Credits

Based on [infinity-flow-s1plus-klipper-watcher](https://github.com/pietou-projects/infinity-flow-s1plus-klipper-watcher)
by Team Factory (MIT). That project worked out the FlowQ REST and websocket endpoints, the S1+ A/B
state mapping (`patch[0]` = A, `patch[1]` = B) and the state-resync-on-reconnect approach. Its Klipper emergency pause/resume macros
are not used here; the blueprint uses the printer's own PAUSE/RESUME. Its original copyright notice is
kept in [LICENSE](LICENSE).

This project rewrites the watcher as an async AppDaemon app that reports S1+ state to Home
Assistant over MQTT; the pause decision moves into a Home Assistant automation.

Developed with assistance from Claude (Anthropic).
