-- Ezra Studio: starts Ezra's local UI server and opens it in a window.
-- Built into an app by make_app.sh. The repo path is filled in at build time.
property repoPath : "__REPO__"
property ezraURL : "http://127.0.0.1:8765/#/home"
property statusURL : "http://127.0.0.1:8765/api/status"
property serverPID : ""

on logPath()
	return (POSIX path of (path to home folder)) & "Library/Logs/Ezra Studio.log"
end logPath

on ezraIsUp()
	set code to do shell script "curl -s -o /dev/null -w '%{http_code}' --max-time 1 " & quoted form of statusURL & " || true"
	return code is "200"
end ezraIsUp

on portIsTaken()
	set r to do shell script "lsof -nP -iTCP:8765 -sTCP:LISTEN -t 2>/dev/null || true"
	return r is not ""
end portIsTaken

on openWindow()
	set chrome to "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
	set hasChrome to (do shell script "test -x " & quoted form of chrome & " && echo yes || echo no") is "yes"
	if hasChrome then
		-- Chrome's app mode gives Ezra its own window with no tabs or address bar.
		do shell script quoted form of chrome & " --app=" & quoted form of ezraURL & " >/dev/null 2>&1 &"
	else
		open location ezraURL
	end if
end openWindow

on startServer()
	set logFile to my logPath()
	-- A login, interactive zsh loads ~/.zshrc, so the server gets ANTHROPIC_API_KEY and
	-- the same PATH as Terminal. Nothing here prints the key; output goes to the log.
	-- Plain ";" (not "&&") so that "&" backgrounds only the server, and $! is its PID.
	set cmd to "cd " & quoted form of repoPath & " || exit 1; echo \"--- $(date) starting Ezra\" >> " & quoted form of logFile & ¬
		"; nohup /bin/zsh -lic 'exec .venv/bin/ezra ui' </dev/null >> " & quoted form of logFile & " 2>&1 & echo $!"
	set serverPID to do shell script cmd
	repeat 60 times
		if my ezraIsUp() then return true
		delay 0.5
	end repeat
	return false
end startServer

on run
	if my ezraIsUp() then
		-- Already running (started earlier, or from Terminal): just show it.
		set serverPID to ""
		my openWindow()
		return
	end if
	if my portIsTaken() then
		display dialog "Something else is using port 8765, so Ezra can't start. Close it and try again." buttons {"OK"} default button 1 with icon caution with title "Ezra Studio"
		quit
		return
	end if
	if my startServer() then
		my openWindow()
	else
		display dialog "Ezra didn't start within 30 seconds. The details are in:" & return & my logPath() buttons {"Show log", "OK"} default button 2 with icon caution with title "Ezra Studio"
		if button returned of result is "Show log" then do shell script "open -a Console " & quoted form of my logPath()
		my stopServer()
		quit
	end if
end run

on reopen
	-- Clicking the Dock icon while it's running opens the window again.
	if my ezraIsUp() then my openWindow()
end reopen

on stopServer()
	if serverPID is not "" then
		do shell script "kill " & serverPID & " 2>/dev/null; for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 " & serverPID & " 2>/dev/null || exit 0; sleep 0.3; done; kill -9 " & serverPID & " 2>/dev/null; true"
		set serverPID to ""
	end if
end stopServer

on quit
	-- Quitting the app stops the server it started (one started from Terminal is left alone).
	my stopServer()
	continue quit
end quit
