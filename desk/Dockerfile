# Desktop of a single owner: XFCE, Claude Code, our look. Build it with ./build.sh.
# Works with the classic builder and with BuildKit.
ARG BASE_REF
FROM ${BASE_REF} AS base

# ---- themes, icons, wallpaper ---------------------------------------------------
FROM base AS themes
ARG GTK_THEME_COMMIT
ARG ICON_THEME_COMMIT
ARG CURSOR_THEME_COMMIT
RUN apt-get update \
  && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends librsvg2-bin xz-utils
COPY assets /assets
COPY build/themes.sh /build/themes.sh
RUN HOME=/root /build/themes.sh

# ---- Claude Code: the unmodified program, no settings, no account ---------------
FROM base AS claude
ARG CLAUDE_VERSION
COPY build/fetch-agent.sh /build/fetch-agent.sh
RUN /build/fetch-agent.sh

# Only the pinned binary may enter the final image.
FROM base AS claude-checked
ARG CLAUDE_VERSION
ARG CLAUDE_SHA256
COPY --from=claude /out/ /in/
COPY build/check-agent.sh /build/check-agent.sh
RUN /build/check-agent.sh /in /out

# ---- Node.js: the official archive, checked against the pinned sum ------------------
FROM base AS node
ARG NODE_VERSION
ARG NODE_SHA256
COPY build/fetch-node.sh /build/fetch-node.sh
RUN /build/fetch-node.sh

# ---- the image ------------------------------------------------------------------
FROM base
RUN apt-get update \
  && DEBIAN_FRONTEND=noninteractive HOME=/root apt-get install -y --no-install-recommends \
    appmenu-gtk3-module \
    appmenu-registrar \
    dconf-cli \
    dconf-gsettings-backend \
    ffmpeg \
    fonts-inter \
    fonts-jetbrains-mono \
    fonts-liberation \
    gpg \
    language-pack-gnome-ru \
    language-pack-ru \
    libnotify-bin \
    libreoffice-calc \
    libreoffice-impress \
    libreoffice-writer \
    plank \
    scrot \
    wmctrl \
    xdotool \
    xfce4-appmenu-plugin \
  && rm -rf /var/lib/apt/lists/*

COPY --from=themes /out/ /
COPY --from=claude-checked /out/ /opt/desk/claude/
COPY --from=node /out/ /
COPY build/noglow.py /tmp/noglow.py
RUN python3 -I /tmp/noglow.py /usr/lib/x86_64-linux-gnu/libplank.so.1 && rm /tmp/noglow.py
COPY build/finish.sh /tmp/finish.sh
RUN HOME=/root /tmp/finish.sh prepare
COPY rootfs/ /
# Whom install-chrome.sh believe.
ARG CHROME_KEY
RUN install -d -m 755 /etc/desk && echo "${CHROME_KEY}" >/etc/desk/chrome-key
RUN HOME=/root /tmp/finish.sh complete && rm /tmp/finish.sh

# Language and time defaults: 40-desk-choices sets those at the
# start. Etc/GMT-3 is UTC+3: the sign of these names is turned round.
ENV LC_ALL=en_US.UTF-8 \
    LANG=en_US.UTF-8 \
    LANGUAGE=en_US:en \
    TZ=Etc/GMT-3 \
    TITLE="Agent Desktop"

# The session is started without the Xsession scripts, so the application menu in the top
# bar needs its variables here.
ENV XDG_CURRENT_DESKTOP=XFCE \
    GTK_MODULES=appmenu-gtk-module \
    UBUNTU_MENUPROXY=1

# One screen pixel per CSS pixel: a phone gives a 390x844 desktop with controls of a normal
# size. The rest switches off what this desktop does not use.
ENV SELKIES_WAYLAND=false \
    SELKIES_USE_CSS_SCALING=true \
    SELKIES_UI_SHOW_SIDEBAR=false \
    SELKIES_COMMAND_ENABLED=false \
    SELKIES_PRINTING_ENABLED=false \
    SELKIES_SECOND_SCREEN=false \
    START_DOCKER=false \
    NO_GAMEPAD=true \
    NO_WEBCAM=true \
    NO_STEAM=true

# Start at 4000 kbps and never go under 1500. The steering of Selkies takes the uneven arrival on a
# phone for a queue: with 17 Mbit/s of room it went down to 100 kbps, and text became squares.
ENV SELKIES_VIDEO_BITRATE=4000,1500-20000

# Only this page may open the stream; run.sh sets the real address of the machine. The base
# image allows every site, and a page open in the desktop's own browser reaches the stream
# past the closed ports: it would see the screen and type into the terminal.
ENV SELKIES_ALLOWED_ORIGINS=http://127.0.0.1:3200
