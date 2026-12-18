FROM nginx:1.27-alpine
COPY index.html styles.css app.js admin.html admin.css admin.js /usr/share/nginx/html/
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 8080
