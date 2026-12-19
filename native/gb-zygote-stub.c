/*
 * gb-zygote-stub: lightweight C replacement for the unused 64-bit zygote_secondary VM.
 *
 * The Googlebook system is 64-bit only (abilist32 is empty), so zygote_secondary never forks
 * any app, yet framework ZygoteProcess methods (e.g. usap pool status, API denylist, hidden-api
 * sampling) connect to ANDROID_SOCKET_zygote_secondary. Answering the tiny text/int wire protocol
 * in ~12 KB RSS avoids keeping a second full ART Zygote VM (~32.5 MB PSS) resident.
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define MAX_LISTENERS 4
#define MAX_CLIENTS   16

enum {
    ST_READ_ARGC = 0,
    ST_READ_ARGS = 1,
};

struct client {
    int fd;
    int state;
    char argc_buf[32];
    size_t argc_len;
    long argc;
    long arg_idx;
    char arg0[64];
    size_t arg0_len;
};

static int set_nonblock(int fd) {
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl < 0) return -1;
    return fcntl(fd, F_SETFL, fl | O_NONBLOCK);
}

static int write_all(int fd, const void *buf, size_t len) {
    const unsigned char *p = (const unsigned char *)buf;
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, p + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                struct pollfd pfd = { .fd = fd, .events = POLLOUT };
                if (poll(&pfd, 1, 1000) <= 0) return -1;
                continue;
            }
            return -1;
        }
        if (w == 0) return -1;
        off += (size_t)w;
    }
    return 0;
}

static void client_reset(struct client *c) {
    c->state = ST_READ_ARGC;
    c->argc_len = 0;
    c->argc = 0;
    c->arg_idx = 0;
    c->arg0_len = 0;
    c->arg0[0] = '\0';
}

static void close_client(struct client *clients, int idx) {
    if (clients[idx].fd >= 0) {
        close(clients[idx].fd);
        clients[idx].fd = -1;
    }
}

static int add_client(struct client *clients, int fd) {
    for (int i = 0; i < MAX_CLIENTS; i++) {
        if (clients[i].fd < 0) {
            set_nonblock(fd);
            clients[i].fd = fd;
            client_reset(&clients[i]);
            return 0;
        }
    }
    return -1;
}

static int send_reply(struct client *c) {
    if (strcmp(c->arg0, "--query-abi-list") == 0) {
        static const unsigned char abi_reply[8] = {
            0x00, 0x00, 0x00, 0x04, 'n', 'o', 'n', 'e'
        };
        return write_all(c->fd, abi_reply, sizeof(abi_reply));
    }
    static const unsigned char ok_reply[4] = { 0x00, 0x00, 0x00, 0x00 };
    return write_all(c->fd, ok_reply, sizeof(ok_reply));
}

static int feed_client(struct client *c) {
    char buf[4096];
    for (;;) {
        ssize_t n = read(c->fd, buf, sizeof(buf));
        if (n < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) return 0;
            return -1;
        }
        if (n == 0) return -1;

        for (ssize_t i = 0; i < n; i++) {
            char ch = buf[i];
            if (c->state == ST_READ_ARGC) {
                if (ch == '\r') continue;
                if (ch == '\n') {
                    if (c->argc_len == 0) return -1;
                    c->argc_buf[c->argc_len] = '\0';
                    char *end = NULL;
                    long argc = strtol(c->argc_buf, &end, 10);
                    if (end == c->argc_buf || *end != '\0' || argc < 1 || argc > 1024) {
                        return -1;
                    }
                    c->argc = argc;
                    c->arg_idx = 0;
                    c->arg0_len = 0;
                    c->arg0[0] = '\0';
                    c->state = ST_READ_ARGS;
                } else if (c->argc_len + 1 < sizeof(c->argc_buf)) {
                    c->argc_buf[c->argc_len++] = ch;
                } else {
                    return -1;
                }
            } else {
                if (ch == '\n') {
                    if (c->arg_idx == 0) {
                        c->arg0[c->arg0_len] = '\0';
                    }
                    c->arg_idx++;
                    if (c->arg_idx >= c->argc) {
                        if (send_reply(c) < 0) return -1;
                        client_reset(c);
                    }
                } else if (ch != '\r' && c->arg_idx == 0 && c->arg0_len + 1 < sizeof(c->arg0)) {
                    c->arg0[c->arg0_len++] = ch;
                }
            }
        }
    }
}

static void add_env_socket(const char *env_name, int *listeners, int *n_listen, struct client *clients) {
    const char *val = getenv(env_name);
    if (!val || !*val) return;
    char *end = NULL;
    long fd_l = strtol(val, &end, 10);
    if (end == val || *end != '\0' || fd_l < 0 || fd_l > 65535) return;
    int fd = (int)fd_l;
    if (listen(fd, 8) == 0) {
        if (*n_listen < MAX_LISTENERS) {
            set_nonblock(fd);
            listeners[(*n_listen)++] = fd;
        }
    } else if (errno == EINVAL || errno == EOPNOTSUPP || errno == EISCONN) {
        /* Already-connected stream socket (e.g., socketpair in test harness). */
        if (add_client(clients, fd) < 0) close(fd);
    }
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);

    int listeners[MAX_LISTENERS];
    int n_listen = 0;
    struct client clients[MAX_CLIENTS];
    for (int i = 0; i < MAX_CLIENTS; i++) {
        clients[i].fd = -1;
    }

    int test_fd = -1;
    for (int i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], "--fd") == 0) {
            test_fd = atoi(argv[++i]);
        }
    }

    if (test_fd >= 0) {
        int acc = 0;
        socklen_t alen = sizeof(acc);
        if (getsockopt(test_fd, SOL_SOCKET, SO_ACCEPTCONN, &acc, &alen) == 0 && acc) {
            set_nonblock(test_fd);
            listeners[n_listen++] = test_fd;
        } else if (listen(test_fd, 8) == 0) {
            set_nonblock(test_fd);
            listeners[n_listen++] = test_fd;
        } else if (add_client(clients, test_fd) < 0) {
            return 1;
        }
    } else {
        add_env_socket("ANDROID_SOCKET_zygote_secondary", listeners, &n_listen, clients);
        add_env_socket("ANDROID_SOCKET_usap_pool_secondary", listeners, &n_listen, clients);
    }

    if (n_listen == 0 && clients[0].fd < 0) {
        fprintf(stderr, "gb-zygote-stub: no zygote socket available\n");
        return 1;
    }

    for (;;) {
        struct pollfd pfds[MAX_LISTENERS + MAX_CLIENTS];
        int pmap[MAX_LISTENERS + MAX_CLIENTS];
        int nfds = 0;

        for (int i = 0; i < n_listen; i++) {
            pfds[nfds].fd = listeners[i];
            pfds[nfds].events = POLLIN;
            pfds[nfds].revents = 0;
            pmap[nfds] = -(i + 1);
            nfds++;
        }
        for (int i = 0; i < MAX_CLIENTS; i++) {
            if (clients[i].fd >= 0) {
                pfds[nfds].fd = clients[i].fd;
                pfds[nfds].events = POLLIN;
                pfds[nfds].revents = 0;
                pmap[nfds] = i;
                nfds++;
            }
        }

        if (nfds == 0) break; /* Connected-fd mode ended cleanly on EOF. */

        int pr = poll(pfds, (nfds_t)nfds, -1);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }

        for (int i = 0; i < nfds; i++) {
            if (pfds[i].revents == 0) continue;
            if (pmap[i] < 0) {
                for (;;) {
                    int cfd = accept(pfds[i].fd, NULL, NULL);
                    if (cfd < 0) break;
                    if (add_client(clients, cfd) < 0) close(cfd);
                }
            } else {
                int idx = pmap[i];
                if (feed_client(&clients[idx]) < 0) {
                    close_client(clients, idx);
                }
            }
        }
    }

    return 0;
}
