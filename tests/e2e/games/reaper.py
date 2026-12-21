# exec a program as a child subreaper (the flag survives execve). Chrome's crashpad handler double-forks
# away from Chrome; with Chrome as subreaper it is reparented to Chrome, so it lands inside the CRIU tree.
import ctypes, os, sys
ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
os.execv(sys.argv[1], sys.argv[1:])
