Set objShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoDir = fso.GetAbsolutePathName(scriptDir & "\..\..")
pythonwExe = repoDir & "\.venv\Scripts\pythonw.exe"
pythonExe = repoDir & "\.venv\Scripts\python.exe"

If fso.FileExists(pythonwExe) Then
    targetExe = pythonwExe
Else
    targetExe = pythonExe
End If

objShell.CurrentDirectory = repoDir
cmd = """" & targetExe & """ -u -m remotelyvibe"
objShell.Run cmd, 0, False
