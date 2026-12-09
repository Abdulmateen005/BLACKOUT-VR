using Blackout.Chunks;
using UnityEngine;

namespace Blackout.Gameplay
{
    /// <summary>
    /// Simple first-person controller for desktop testing (guide Phase 2, step 10). Add it to the
    /// Main Camera. It is replaced by the XR rig in Phase 9.
    ///
    ///   W A S D  move      Shift  run      Mouse  look      F  fly on/off (Space up, Ctrl down)
    ///   Esc  free the mouse      Click  capture the mouse again
    ///
    /// The player stays frozen until the first chunks are built and cannot leave the playable radius.
    /// </summary>
    [RequireComponent(typeof(CharacterController))]
    public sealed class SimplePlayer : MonoBehaviour
    {
        public float walkSpeed = 4f;
        public float runSpeed = 9f;
        public float flySpeed = 40f;
        public float lookSpeed = 1f;
        public float eyeHeight = 1.7f;
        public float gravity = 20f;
        [Tooltip("Start at the play-area centre (0, 0).")]
        public bool startAtCenter = true;
        public bool startFlying;

        CharacterController body;
        float yaw, pitch, fallSpeed;
        bool flying;

        void Awake()
        {
            body = GetComponent<CharacterController>();
            body.height = 1.8f;
            body.radius = 0.3f;
            // The camera is the pivot, so the capsule hangs below it: feet at eyeHeight under the camera.
            body.center = new Vector3(0f, body.height * 0.5f - eyeHeight, 0f);
            body.stepOffset = 0.3f;
            if (startAtCenter) transform.position = new Vector3(0f, eyeHeight + 0.1f, 0f);
            yaw = transform.eulerAngles.y;
            flying = startFlying;
            if (flying) transform.position += Vector3.up * 60f;
            body.enabled = !flying;
        }

        void Update()
        {
            ReadInput(out Vector2 move, out Vector2 look, out float lift, out bool run, out bool toggleFly,
                      out bool release, out bool capture);

            if (release) Cursor.lockState = CursorLockMode.None;
            if (capture) Cursor.lockState = CursorLockMode.Locked;
            Cursor.visible = Cursor.lockState != CursorLockMode.Locked;

            if (Cursor.lockState == CursorLockMode.Locked)
            {
                yaw += look.x * lookSpeed;
                pitch = Mathf.Clamp(pitch - look.y * lookSpeed, -89f, 89f);
            }
            transform.rotation = Quaternion.Euler(pitch, yaw, 0f);

            ChunkManager manager = ChunkManager.Instance;
            if (manager != null && !manager.IsReady) return;    // wait for the ground to exist

            if (toggleFly)
            {
                flying = !flying;
                body.enabled = !flying;
                fallSpeed = 0f;
            }

            Quaternion heading = Quaternion.Euler(0f, yaw, 0f);
            Vector3 step;
            if (flying)
            {
                step = (heading * new Vector3(move.x, 0f, move.y) + Vector3.up * lift) * (flySpeed * (run ? 3f : 1f) * Time.deltaTime);
            }
            else
            {
                fallSpeed = body.isGrounded ? 1f : fallSpeed + gravity * Time.deltaTime;
                step = heading * new Vector3(move.x, 0f, move.y) * ((run ? runSpeed : walkSpeed) * Time.deltaTime);
                step.y = -fallSpeed * Time.deltaTime;
            }

            // Invisible wall at the edge of the playable area.
            if (manager != null)
            {
                Vector3 target = manager.ClampToPlayArea(transform.position + step);
                step = target - transform.position;
            }

            if (flying) transform.position += step;
            else body.Move(step);
        }

        static void ReadInput(out Vector2 move, out Vector2 look, out float lift, out bool run, out bool toggleFly,
                              out bool release, out bool capture)
        {
#if ENABLE_INPUT_SYSTEM && !ENABLE_LEGACY_INPUT_MANAGER
            var keyboard = UnityEngine.InputSystem.Keyboard.current;
            var mouse = UnityEngine.InputSystem.Mouse.current;
            move = Vector2.zero;
            look = Vector2.zero;
            lift = 0f;
            run = toggleFly = release = capture = false;
            if (keyboard != null)
            {
                move.x = (keyboard.dKey.isPressed ? 1f : 0f) - (keyboard.aKey.isPressed ? 1f : 0f);
                move.y = (keyboard.wKey.isPressed ? 1f : 0f) - (keyboard.sKey.isPressed ? 1f : 0f);
                lift = (keyboard.spaceKey.isPressed ? 1f : 0f) - (keyboard.leftCtrlKey.isPressed ? 1f : 0f);
                run = keyboard.leftShiftKey.isPressed;
                toggleFly = keyboard.fKey.wasPressedThisFrame;
                release = keyboard.escapeKey.wasPressedThisFrame;
            }
            if (mouse != null)
            {
                look = mouse.delta.ReadValue() * 0.1f;
                capture = mouse.leftButton.wasPressedThisFrame;
            }
#else
            move = new Vector2((Input.GetKey(KeyCode.D) ? 1f : 0f) - (Input.GetKey(KeyCode.A) ? 1f : 0f),
                               (Input.GetKey(KeyCode.W) ? 1f : 0f) - (Input.GetKey(KeyCode.S) ? 1f : 0f));
            look = new Vector2(Input.GetAxisRaw("Mouse X"), Input.GetAxisRaw("Mouse Y")) * 2f;
            lift = (Input.GetKey(KeyCode.Space) ? 1f : 0f) - (Input.GetKey(KeyCode.LeftControl) ? 1f : 0f);
            run = Input.GetKey(KeyCode.LeftShift);
            toggleFly = Input.GetKeyDown(KeyCode.F);
            release = Input.GetKeyDown(KeyCode.Escape);
            capture = Input.GetMouseButtonDown(0);
#endif
            if (move.sqrMagnitude > 1f) move.Normalize();
        }
    }
}
