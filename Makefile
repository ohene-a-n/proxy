src = $(wildcard *.c)
obj = $(src:.c=.o)
CC = gcc 
CFLAGS = -Wall -Wextra -pthread -I/opt/homebrew/opt/openssl@3/include
LDFLAGS = -pthread -lssl -lcrypto -L/opt/homebrew/opt/openssl@3/lib

proxy: $(obj)
	$(CC) -o $@ $^ $(LDFLAGS)

$(obj): http.h cert.h llm.h

# make run                      builds, then starts the proxy with proxy.env
# make run PORT=8080            on another port
PORT ?= 9080
CA_CERT ?= proxyCrts/proxy_ca.crt
CA_KEY ?= proxyCrts/proxy_ca.key

.PHONY: run clean
run: proxy
	set -a; . ./proxy.env; set +a; ./proxy $(PORT) $(CA_CERT) $(CA_KEY)

clean: 
	rm -f $(obj) proxy *.o
