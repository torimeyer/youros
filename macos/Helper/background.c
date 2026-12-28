// yourOS-background: the one background item yourOS registers with macOS.
//
// macOS names a background item after the program it starts. Starting a script
// directly shows people a notice about "run-engine.sh". Starting this small
// signed program from inside yourOS.app shows "yourOS" instead. It immediately
// becomes the script it was given.

#include <stdio.h>
#include <unistd.h>

int main(int argc, char *argv[]) {
    if (argc != 2) {
        fprintf(stderr, "usage: yourOS-background <script>\n");
        return 64;
    }
    char *const args[] = {"/bin/bash", argv[1], NULL};
    execv(args[0], args);
    perror("yourOS-background");
    return 71;
}
