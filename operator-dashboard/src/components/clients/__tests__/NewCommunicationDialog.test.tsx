/**
 * BUGS #270: the dialog sent `parseInt(clientId, 10)`, which is NaN (null on the
 * wire) for every real `client-…` id, so logging a communication always failed.
 */
import { render, screen, fireEvent } from '@testing-library/react';
import { NewCommunicationDialog } from '../NewCommunicationDialog';

describe('NewCommunicationDialog', () => {
  it('submits the real string client id, not a parsed number', () => {
    const onSubmit = jest.fn();
    const { container } = render(
      <NewCommunicationDialog
        clientId="client-b03b024122c0"
        onClose={jest.fn()}
        onSubmit={onSubmit}
        isSubmitting={false}
      />
    );

    const subjectInput = container.querySelector('input[type="text"][required]') as HTMLInputElement;
    fireEvent.change(subjectInput, {
      target: { value: 'Kickoff call' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Log Communication' }));

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      client_id: 'client-b03b024122c0',
      subject: 'Kickoff call',
    });
  });
});
