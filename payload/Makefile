# Agente PS5 Space Explorer
#   make            -> ps5space-agent.elf e ps5space-icona.elf per la PS5 (serve PS5_PAYLOAD_SDK)
#   make host       -> agent-host e icona-host per i test su Linux
#   make install    -> copia gli ELF nell'app (ps5space/payload/)
#   make webui.h    -> rigenera l'interfaccia web e l'icona incluse negli ELF

ELF  := ps5space-agent.elf
ICON := ps5space-icona.elf

all: $(ELF) $(ICON)

# stesse opzioni e librerie di ftpsrv-ps5.elf, nessuno strip
$(ELF): agent.c webui.h tile.h icon.h
ifndef PS5_PAYLOAD_SDK
	$(error PS5_PAYLOAD_SDK non definito: scarica https://github.com/ps5-payload-dev/sdk)
endif
	$(PS5_PAYLOAD_SDK)/bin/prospero-clang -Wall -Werror -O2 -o $@ $<

# icona in Contenuti multimediali: stesse librerie del campione install_app dell'SDK
$(ICON): icona.c icon.h tile.h
ifndef PS5_PAYLOAD_SDK
	$(error PS5_PAYLOAD_SDK non definito: scarica https://github.com/ps5-payload-dev/sdk)
endif
	$(PS5_PAYLOAD_SDK)/bin/prospero-clang -Wall -Werror -O2 -o $@ $< \
		-lSceIpmi -lSceAppInstUtil -lSceUserService -lSceSystemService

host: agent-host icona-host

agent-host: agent.c webui.h tile.h icon.h
	cc -Wall -Werror -Wno-format-truncation -O2 -pthread -o $@ $<

icona-host: icona.c icon.h tile.h
	cc -Wall -Werror -Wno-format-truncation -O2 -DICON_HOST -o $@ $<

# interfaccia web e icona incluse negli ELF (rigenerate quando cambiano i file)
webui.h icon.h &: gen_webui.py icon0.png $(wildcard ../ps5space/static/*) ../ps5space/__init__.py
	python3 gen_webui.py

install: $(ELF) $(ICON)
	mkdir -p ../ps5space/payload
	cp $(ELF) $(ICON) ../ps5space/payload/

clean:
	rm -f $(ELF) $(ICON) agent-host icona-host
