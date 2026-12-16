package com.mia.fitness.infrastructure.client;

import com.mia.fitness.application.dto.BiomechanicsAgentRequestDto;
import com.mia.fitness.application.dto.BiomechanicsAgentResponseDto;
import com.mia.fitness.application.dto.BiomechanicsFeedbackRequestDto;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.MediaType;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

import java.time.Duration;
import java.util.List;

/**
 * Typed RestClient adapter communicating with the Python FastAPI biomechanics-agent microservice.
 * Provides graceful degradation if the Python service is unavailable or times out.
 */
@Component
public class BiomechanicsAgentClient {

    private static final Logger log = LoggerFactory.getLogger(BiomechanicsAgentClient.class);

    private final RestClient restClient;

    @Autowired
    public BiomechanicsAgentClient(
            @Value("${app.biomechanics-agent.url:http://localhost:8000}") String baseUrl,
            @Value("${app.biomechanics-agent.timeout-ms:15000}") int timeoutMs
    ) {
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(Duration.ofMillis(Math.min(5000, timeoutMs)));
        factory.setReadTimeout(Duration.ofMillis(timeoutMs));

        this.restClient = RestClient.builder()
                .baseUrl(baseUrl)
                .requestFactory(factory)
                .build();
    }

    public BiomechanicsAgentClient(RestClient restClient) {
        this.restClient = restClient;
    }

    public BiomechanicsAgentResponseDto analyzeKeyframes(BiomechanicsAgentRequestDto request) {
        try {
            BiomechanicsAgentResponseDto response = restClient.post()
                    .uri("/api/v1/analyze")
                    .contentType(MediaType.APPLICATION_JSON)
                    .body(request)
                    .retrieve()
                    .body(BiomechanicsAgentResponseDto.class);

            if (response != null) {
                return response;
            }
            return fallbackResponse("Empty response received from biomechanics-agent.");
        } catch (Exception ex) {
            log.warn("Python biomechanics-agent unavailable ({}); returning graceful fallback.", ex.getMessage());
            return fallbackResponse("Biomechanics Python agent unavailable: " + ex.getMessage());
        }
    }

    public java.util.Map<String, Object> saveFeedback(BiomechanicsFeedbackRequestDto feedback) {
        try {
            @SuppressWarnings("unchecked")
            java.util.Map<String, Object> res = restClient.post()
                    .uri("/api/v1/feedback")
                    .contentType(MediaType.APPLICATION_JSON)
                    .body(feedback)
                    .retrieve()
                    .body(java.util.Map.class);
            return res != null ? res : java.util.Map.of("status", "stored");
        } catch (Exception ex) {
            log.warn("Failed to persist biomechanics feedback ({}).", ex.getMessage());
            return java.util.Map.of("status", "queued_offline", "message", ex.getMessage());
        }
    }

    private BiomechanicsAgentResponseDto fallbackResponse(String reason) {
        return new BiomechanicsAgentResponseDto(
                "low_confidence",
                new BiomechanicsAgentResponseDto.ComputedMetrics(
                        null, null, null, null, null, null, null, "hip"
                ),
                "Servicio de agente biomecánico temporalmente no disponible.",
                "Usa los ángulos locales calculados en dispositivo mientras se restablece el agente Python.",
                "Degradación elegante activada sin pérdida de registro de entrenamiento.",
                List.of(reason)
        );
    }
}
