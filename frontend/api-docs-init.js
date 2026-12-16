SwaggerUIBundle({
  dom_id: '#swagger-ui',
  url: document.getElementById('swagger-ui').dataset.specUrl,
  deepLinking: true,
  filter: true,
  persistAuthorization: false,
  validatorUrl: null,
})
