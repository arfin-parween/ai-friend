FROM node:24-slim
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts
COPY index.js core.js ./
RUN mkdir /data && chown node /data
USER node
CMD ["node", "index.js"]
