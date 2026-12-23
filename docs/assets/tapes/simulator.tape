# The engine simulator answering like an engine, from the repository root:
# vhs docs/assets/tapes/simulator.tape (or `just readme-gifs`). Needs Docker.
# `just sim` runs the same services in the foreground; the tape starts them in
# the background so that it can call one.

Output docs/assets/terminal/simulator.gif

Require docker
Require curl
Require jq

Set Shell "bash"
Set FontSize 15
Set Width 1100
Set Height 340
Set Padding 22
Set Theme "GitHub Dark"
Set WindowBar Colorful
Set BorderRadius 10
Set Framerate 12
Set TypingSpeed 35ms

Hide
Type "export PS1='$ ' BASH_SILENCE_DEPRECATION_WARNING=1; clear"
Enter
Show

Type "docker compose up --detach --wait"
Sleep 500ms
Enter
Wait+Line@120s /^\$\s*$/
Sleep 2s
Type `curl -s http://127.0.0.1:18000/v1/chat/completions -H 'Content-Type: application/json' -d '{"model": "test/recogniser", "messages": [{"role": "user", "content": "hello"}]}' | jq '.choices[0].message'`
Sleep 800ms
Enter
Wait+Line@30s /^\$\s*$/
Sleep 5s

Hide
Type "docker compose down"
Enter
Sleep 8s
