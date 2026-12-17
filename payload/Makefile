# Agente PS5 Space Explorer
#   make            -> ps5space-agent.elf per la PS5 (serve PS5_PAYLOAD_SDK)
#   make host       -> agent-host per i test su Linux
#   make install    -> copia l'ELF nell'app (ps5space/payload/)

ELF := ps5space-agent.elf

all: $(ELF)

# stesse opzioni di ftpsrv-ps5.elf: stesse librerie, nessuno strip
$(ELF): agent.c
ifndef PS5_PAYLOAD_SDK
	$(error PS5_PAYLOAD_SDK non definito: scarica https://github.com/ps5-payload-dev/sdk)
endif
	$(PS5_PAYLOAD_SDK)/bin/prospero-clang -Wall -Werror -O2 -o $@ $<

host: agent-host

agent-host: agent.c
	cc -Wall -Werror -Wno-format-truncation -O2 -pthread -o $@ $<

install: $(ELF)
	mkdir -p ../ps5space/payload
	cp $(ELF) ../ps5space/payload/

clean:
	rm -f $(ELF) agent-host
