# Agente PS5 Space Explorer
#   make            -> ps5space-agent.elf per la PS5 (serve PS5_PAYLOAD_SDK)
#   make host       -> agent-host per i test su Linux
#   make install    -> copia l'ELF nell'app (ps5space/payload/)
#   make webui.h    -> rigenera l'interfaccia web inclusa nell'ELF

ELF := ps5space-agent.elf

all: $(ELF)

# stesse opzioni di ftpsrv-ps5.elf, nessuno strip; in più libSceAppInstUtil per
# l'icona nel menu (funzioni importate weak: se mancano l'agente parte lo stesso)
$(ELF): agent.c webui.h
ifndef PS5_PAYLOAD_SDK
	$(error PS5_PAYLOAD_SDK non definito: scarica https://github.com/ps5-payload-dev/sdk)
endif
	$(PS5_PAYLOAD_SDK)/bin/prospero-clang -Wall -Werror -O2 -o $@ $< -lSceAppInstUtil

host: agent-host

agent-host: agent.c webui.h
	cc -Wall -Werror -Wno-format-truncation -O2 -pthread -o $@ $<

# interfaccia web inclusa nell'ELF (rigenerata quando cambiano i file di static/)
webui.h: gen_webui.py icon0.png $(wildcard ../ps5space/static/*) ../ps5space/__init__.py
	python3 gen_webui.py

install: $(ELF)
	mkdir -p ../ps5space/payload
	cp $(ELF) ../ps5space/payload/

clean:
	rm -f $(ELF) agent-host
